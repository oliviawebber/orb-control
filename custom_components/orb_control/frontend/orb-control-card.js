/**
 * Orb Control frontend: the dashboard card and the sidebar panel.
 *
 * Both live in this one module so the browser loads a single file and the
 * card and panel are always the same version.
 *
 * Card: a Lovelace card for picking a set of lights and applying changes
 * (on/off/toggle, brightness, color, candle effect) to all of them at once.
 * The selected lights are listed by area, each with an X to remove it (an
 * area's X removes all of its lights). Buttons near the top, one per area with
 * lights, switch the selection to that area. Typing in the search box pops up
 * matching areas and lights (by name or entity ID); pick one to add it.
 * The candle effect makes brightness flicker like a flame between a low and
 * a high level, changing every so often (the interval) with an occasional
 * dip (a gust). It runs in Home Assistant, so it continues with the page
 * closed; lights running it show a small flickering candle in the list.
 *
 * Card config:
 *   type: custom:orb-control-card
 *   title: Orb Control            # optional
 *   entities:                     # optional; defaults to every light
 *     - light.kitchen
 *     - light.hallway
 *   selection: living_room        # optional; name of the selection
 *                                 # (default: "default")
 *
 * Presets save the selected lights with each one's on/off state, brightness,
 * color and candle effect under a name; applying one selects those lights
 * and puts them back as they were.
 *
 * Each browser keeps its own selections (in localStorage), so every device
 * can control different lights. Cards and the panel with the same selection
 * name share it, across tabs too. Presets are saved by the integration for
 * each Home Assistant user, so they follow the user to every device. Light
 * settings, such as the candle effect, are stored by the integration and are
 * the same everywhere.
 */

// Must match "version" in manifest.json (tests/test_frontend.py checks this).
const CARD_VERSION = "0.0.19";

const CARD_TAG = "orb-control-card";
const PANEL_TAG = "orb-control-panel";
const CANDLE_WS_PREFIX = "orb_control/candle/";
const PRESETS_WS_PREFIX = "orb_control/presets/";

// Color swatches. Whites set a color temperature (Home Assistant converts it
// for RGB-only lights); the rest set an RGB color.
const COLOR_PRESETS = [
  { name: "Warm white", kelvin: 2700 },
  { name: "Cool white", kelvin: 6000 },
  { name: "Red", rgb: [255, 59, 48] },
  { name: "Orange", rgb: [255, 149, 0] },
  { name: "Yellow", rgb: [255, 214, 10] },
  { name: "Green", rgb: [52, 199, 89] },
  { name: "Blue", rgb: [10, 132, 255] },
  { name: "Purple", rgb: [175, 82, 222] },
  { name: "Pink", rgb: [255, 55, 135] },
];
const SELECTION_STORAGE_PREFIX = "orb-control.selection.";
// Where versions before 0.0.20 kept presets, per browser. Moved to the user's
// account the first time a card loads, then removed.
const LEGACY_PRESETS_STORAGE_KEY = "orb-control.presets";
// Must match PRESET_NAME_MAX in presets.py.
const PRESET_NAME_MAX = 40;
// Shortest candle interval in seconds; must match MIN_INTERVAL in candle.py.
const MIN_INTERVAL = 1;

// ---- selections, kept per browser ------------------------------------------

// Selection name -> listeners, so cards on the page sharing a selection stay
// in sync. Other tabs hear about changes through the "storage" event.
const selectionListeners = new Map();
// This page's latest copy of each selection, and which of them couldn't be
// written to localStorage (blocked or full): those last until reload.
const memorySelections = new Map();
const unsavedSelections = new Set();

function loadSelection(name) {
  // Saving failed in this page (storage blocked or full): its copy is newer.
  if (unsavedSelections.has(name)) return memorySelections.get(name) || [];
  try {
    const ids = JSON.parse(localStorage.getItem(SELECTION_STORAGE_PREFIX + name));
    if (Array.isArray(ids)) return ids.filter((id) => typeof id === "string");
  } catch {
    // Unavailable or corrupt: treat as empty.
  }
  // Missing, e.g. cleared in another tab.
  return [];
}

/** Save a selection and tell this page's cards; false if it couldn't be stored. */
function saveSelection(name, ids) {
  memorySelections.set(name, ids);
  let stored = true;
  try {
    if (ids.length) localStorage.setItem(SELECTION_STORAGE_PREFIX + name, JSON.stringify(ids));
    else localStorage.removeItem(SELECTION_STORAGE_PREFIX + name);
  } catch {
    stored = false;
  }
  if (stored) unsavedSelections.delete(name);
  else unsavedSelections.add(name);
  notifySelection(name);
  return stored;
}

function notifySelection(name) {
  const ids = loadSelection(name);
  for (const listener of selectionListeners.get(name) || []) listener(ids);
}

/** Call `listener` with the selection's lights whenever it changes; returns an unsubscribe. */
function watchSelection(name, listener) {
  if (!selectionListeners.has(name)) selectionListeners.set(name, new Set());
  selectionListeners.get(name).add(listener);
  return () => selectionListeners.get(name)?.delete(listener);
}

// ---- presets, saved per user by the integration ---------------------------

// A preset: { name, saved (ISO time), lights: { entity_id: settings } }, where
// settings is { state: "on" | "off" | null (unavailable when saved),
// brightness?, rgb_color?, color_temp_kelvin?, candle?: { low, high,
// interval, gust } }. Each card subscribes to the user's list.

// One import per page load is enough; a repeat would add nothing anyway.
let legacyImport = null;

/**
 * Move presets this browser kept before 0.0.20 to the user's account, then
 * forget them here. Presets whose name the user already has stay out.
 */
function importLegacyPresets(hass) {
  if (legacyImport) return legacyImport;
  let list;
  try {
    list = JSON.parse(localStorage.getItem(LEGACY_PRESETS_STORAGE_KEY));
  } catch {
    // Unavailable or corrupt: nothing to move.
  }
  if (!Array.isArray(list)) return (legacyImport = Promise.resolve(0));
  legacyImport = hass
    .callWS({ type: PRESETS_WS_PREFIX + "import", presets: list })
    .then(({ added }) => {
      try {
        localStorage.removeItem(LEGACY_PRESETS_STORAGE_KEY);
      } catch {
        // Can't remove it: the next import skips the names already moved.
      }
      return added;
    });
  // On failure the presets stay in this browser and the next page load tries
  // again; retrying now would repeat the error on every render.
  return legacyImport;
}

function samePresetName(a, b) {
  return a.localeCompare(b, undefined, { sensitivity: "accent" }) === 0;
}

window.addEventListener("storage", (ev) => {
  if (ev.key === null) {
    // Storage cleared in another tab.
    for (const name of selectionListeners.keys()) notifySelection(name);
  } else if (ev.key.startsWith(SELECTION_STORAGE_PREFIX)) {
    notifySelection(ev.key.slice(SELECTION_STORAGE_PREFIX.length));
  }
});

const STYLE = `
  /* Home Assistant's own controls load lazily, so a card can't rely on them.
     These styles copy them, using the same theme variables: control buttons and
     sliders, tiles, chips, text fields and alerts. Fallbacks match the default
     theme. */
  :host { --orb-radius: var(--ha-card-features-border-radius, var(--ha-border-radius-lg, 12px));
          --orb-control-height: 42px;
          --orb-light-color: var(--state-light-active-color, #ffc107);
          --orb-medium: var(--ha-font-weight-medium, 500); }
  ha-card { padding: 16px; font-size: var(--ha-font-size-m, 14px); }
  .header { display: flex; align-items: baseline; justify-content: space-between; gap: 8px; }
  .title { font-size: var(--ha-card-header-font-size, var(--ha-font-size-2xl, 24px));
           font-family: var(--ha-card-header-font-family, inherit); letter-spacing: -0.012em;
           line-height: var(--ha-line-height-condensed, 1.2); color: var(--ha-card-header-color, var(--primary-text-color)); }
  .count { color: var(--secondary-text-color); white-space: nowrap; }
  ul { list-style: none; margin: 0; padding: 0; }

  /* On the sidebar page the card is the page: tiles sit on the background, as
     on a dashboard, and only the controls keep a card around them. */
  :host([page]) ha-card { padding: 0; background: none; border: none; box-shadow: none; backdrop-filter: none; }
  :host([page]) .title { font-size: var(--ha-font-size-l, 16px); letter-spacing: 0.1px; }
  :host([page]) .header { padding: 0 4px; }
  :host([page]) .controls { padding: 16px; background: var(--ha-card-background, var(--card-background-color, #fff));
                            border: var(--ha-card-border-width, 1px) solid var(--ha-card-border-color, var(--divider-color, #e0e0e0));
                            border-radius: var(--ha-card-border-radius, var(--ha-border-radius-lg, 12px));
                            box-shadow: var(--ha-card-box-shadow, none); }

  /* Buttons: ha-button, small. */
  button { font: inherit; color: inherit; cursor: pointer; -webkit-tap-highlight-color: transparent; }
  .button { box-sizing: border-box; height: 32px; padding: 0 12px; border: none; white-space: nowrap;
            border-radius: var(--ha-button-border-radius, var(--ha-border-radius-pill, 9999px));
            background: none; color: var(--primary-color); font-weight: var(--orb-medium); line-height: 1;
            position: relative; overflow: hidden; }
  .button::before { content: ""; position: absolute; inset: 0; background: currentColor; opacity: 0;
                    pointer-events: none; transition: opacity 150ms ease-out; }
  @media (hover: hover) { .button:hover:not(:disabled)::before { opacity: 0.08; } }
  .button:active:not(:disabled)::before { opacity: 0.14; }
  .button:focus-visible { outline: 2px solid var(--primary-color); outline-offset: -2px; }
  .button.accent { height: 40px; padding: 0 16px; background: var(--primary-color); color: var(--text-primary-color, #fff); }
  .button.accent:focus-visible { outline-offset: 2px; }
  .button:disabled { color: var(--disabled-text-color); cursor: default; }
  button.remove { flex-shrink: 0; display: inline-flex; align-items: center; justify-content: center;
                  width: 36px; height: 36px; padding: 0; border: none; border-radius: 50%;
                  background: none; color: var(--secondary-text-color); --mdc-icon-size: 20px; }
  button.remove:hover, button.remove:focus-visible { background: var(--divider-color); color: var(--primary-text-color); }
  button.remove:focus-visible { outline: none; }

  /* Text fields: ha-input-search, outlined. */
  .search, .preset-name { display: block; width: 100%; height: 40px; box-sizing: border-box; padding: 0 12px;
            font: inherit; border-radius: var(--ha-border-radius-md, 8px);
            border: 1px solid var(--ha-color-border-neutral-quiet, var(--divider-color));
            background: var(--card-background-color); color: var(--primary-text-color);
            transition: border-color 150ms ease-in-out; }
  .search::placeholder, .preset-name::placeholder { color: var(--secondary-text-color); opacity: 1; }
  .search:hover, .preset-name:hover { border-color: var(--ha-color-border-neutral-normal, var(--outline-hover-color, var(--divider-color))); }
  .search:focus, .preset-name:focus { outline: none; border-color: var(--primary-color); box-shadow: 0 0 0 1px var(--primary-color); }

  /* Presets: chips. */
  .presets { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; margin-top: 12px; }
  .presets-title { padding-inline-start: 4px; font-weight: var(--orb-medium); color: var(--secondary-text-color); }
  /* The chips wrap together with the label and the save button. */
  .preset-list { display: contents; }
  .preset { display: inline-flex; align-items: center; max-width: 100%; height: 32px; box-sizing: border-box;
            overflow: hidden; border-radius: 16px;
            border: 1px solid var(--ha-assist-chip-outline-color, var(--outline-color, var(--divider-color))); }
  .preset .apply { min-width: 0; height: 100%; overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
                   padding: 0 4px 0 16px; border: none; background: none; font-weight: var(--orb-medium); }
  @media (hover: hover) { .preset:hover { background: var(--secondary-background-color); } }
  .preset .apply:focus-visible { outline: 2px solid var(--primary-color); outline-offset: -2px; border-radius: 16px 0 0 16px; }
  .preset button.remove { width: 26px; height: 26px; margin-inline-end: 3px; --mdc-icon-size: 16px; }
  .preset-form { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; margin-top: 12px; }
  .preset-form .preset-name { flex: 1; width: auto; min-width: 120px; }
  .preset-form .cancel { height: 40px; }
  .preset-hint { flex-basis: 100%; padding: 0 4px; font-size: var(--ha-font-size-s, 12px); color: var(--secondary-text-color); }

  /* Messages: ha-alert. */
  .notice, .error, .version.mismatch { position: relative; display: flex; align-items: center; gap: 8px;
            margin-top: 12px; padding: 8px 12px; min-height: 40px; box-sizing: border-box; line-height: normal;
            --alert-color: var(--info-color, #039be5); }
  .notice::after, .error::after, .version.mismatch::after { content: ""; position: absolute; inset: 0;
            border-radius: var(--ha-border-radius-sm, 4px); background: var(--alert-color); opacity: 0.12; pointer-events: none; }
  .error { --alert-color: var(--error-color, #db4437); }
  .version.mismatch { --alert-color: var(--warning-color, #ffa600); }
  .notice-text { flex: 1; }
  .empty { padding: 8px 4px; color: var(--secondary-text-color); }
  .version { margin-top: 12px; font-size: var(--ha-font-size-s, 12px); text-align: end; color: var(--secondary-text-color); }
  .version.mismatch { text-align: start; font-size: inherit; color: var(--primary-text-color); }

  /* Area buttons copy the area tiles on Home Assistant's overview page: a
     compact, vertical hui-area-card two grid rows tall. That card and the
     tile elements inside it load lazily, so they can't be relied on here. */
  .areas { display: grid; grid-template-columns: repeat(auto-fill, minmax(100px, 1fr));
           gap: var(--ha-section-grid-row-gap, 8px) var(--ha-section-grid-column-gap, 8px); margin-top: 12px; }
  .area-tile { --tile-color: var(--state-icon-color, #44739e);
               position: relative; box-sizing: border-box; min-width: 0; overflow: hidden;
               height: calc(2 * var(--ha-section-grid-row-height, 56px) + var(--ha-section-grid-row-gap, 8px));
               display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 2px;
               padding: 10px 8px; text-align: center; color: var(--primary-text-color);
               background: var(--ha-card-background, var(--card-background-color, #fff));
               border: var(--ha-card-border-width, 1px) solid var(--ha-card-border-color, var(--divider-color, #e0e0e0));
               border-radius: var(--ha-card-border-radius, var(--ha-border-radius-lg, 12px));
               box-shadow: var(--ha-card-box-shadow, none); -webkit-tap-highlight-color: transparent;
               transition: box-shadow 180ms ease-in-out, border-color 180ms ease-in-out; }
  .area-tile::before { content: ""; position: absolute; inset: 0; background: var(--tile-color);
                       opacity: 0; pointer-events: none; transition: opacity 180ms ease-in-out; }
  @media (hover: hover) { .area-tile:hover::before { opacity: 0.04; } }
  .area-tile[aria-pressed="true"]::before { opacity: 0.12; }
  .area-tile:active::before { opacity: 0.12; }
  .area-tile[aria-pressed="true"], .area-tile[aria-pressed="mixed"] { --tile-color: var(--primary-color); }
  .area-tile[aria-pressed="true"], .area-tile:focus-visible {
    outline: none; border-color: var(--tile-color);
    box-shadow: var(--ha-card-box-shadow, 0 0 0 0 transparent), 0 0 0 1px var(--tile-color); }
  .area-tile:focus-visible { outline: 2px solid var(--primary-color); outline-offset: 2px; }
  .area-tile ha-icon { flex-shrink: 0; display: flex; align-items: center; justify-content: center;
                       width: 36px; height: 36px; --mdc-icon-size: 24px; color: var(--tile-color);
                       transition: color 180ms ease-in-out; }
  .area-tile .area-info { width: 100%; min-height: 48px; display: flex; flex-direction: column;
                          justify-content: center; gap: 2px; }
  .area-tile .area-name { min-height: 32px; display: flex; align-items: center; justify-content: center;
                          font-size: var(--ha-font-size-m, 14px); font-weight: var(--ha-font-weight-medium, 500);
                          line-height: 16px; letter-spacing: 0.1px; }
  .area-tile .area-name span { display: -webkit-box; -webkit-box-orient: vertical; -webkit-line-clamp: 2;
                               overflow: hidden; overflow-wrap: anywhere; }
  .area-tile .area-selected { overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
                              font-size: var(--ha-font-size-s, 12px); font-weight: var(--ha-font-weight-normal, 400);
                              line-height: var(--ha-line-height-condensed, 1.2); letter-spacing: 0.4px; }
  .picker { position: relative; margin-top: 12px; }
  .picker .search-icon { position: absolute; top: 10px; inset-inline-start: 12px; --mdc-icon-size: 20px;
                         color: var(--secondary-text-color); pointer-events: none; }
  .search { padding-inline-start: 40px; }
  .results { position: absolute; z-index: 10; top: calc(100% + 4px); left: 0; right: 0;
             max-height: 296px; overflow-y: auto; padding: 4px; box-sizing: border-box;
             border-radius: var(--ha-border-radius-md, 8px);
             border: 1px solid var(--divider-color); background: var(--card-background-color);
             box-shadow: var(--ha-box-shadow-m, 0 4px 16px rgba(0, 0, 0, 0.25)); }
  .results li.option { display: flex; align-items: center; gap: 12px; min-height: 48px; box-sizing: border-box;
                       padding: 4px 12px; border-radius: var(--ha-border-radius-sm, 4px); cursor: pointer; }
  .results li.option.active { background: var(--secondary-background-color); }
  .results .label { flex: 1; min-width: 0; display: flex; flex-direction: column; }
  .results .sub, .results .kind { font-size: var(--ha-font-size-s, 12px); color: var(--secondary-text-color); }
  .results .kind { white-space: nowrap; }
  .name, .results .sub { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  li.note { padding: 8px 4px; color: var(--secondary-text-color); }
  .results li.note { padding: 12px; }

  .selected-header { display: flex; align-items: center; justify-content: space-between; gap: 8px;
                     min-height: 32px; margin: 16px 0 8px; }
  .selected-title { padding-inline-start: 4px; font-size: var(--ha-font-size-l, 16px); letter-spacing: 0.1px; white-space: nowrap; }

  /* Selected lights: tile cards. The padding keeps shadows from being cut off. */
  .lights { max-height: 376px; overflow-y: auto; margin: -2px; padding: 2px;
            display: grid; grid-template-columns: repeat(auto-fill, minmax(min(240px, 100%), 1fr)); gap: 8px; }
  .lights li.light { --tile-color: var(--state-inactive-color, #9e9e9e);
                     box-sizing: border-box; min-width: 0; height: 56px; display: flex; align-items: center; gap: 10px;
                     padding: 0 8px 0 10px; background: var(--ha-card-background, var(--card-background-color, #fff));
                     border: var(--ha-card-border-width, 1px) solid var(--ha-card-border-color, var(--divider-color, #e0e0e0));
                     border-radius: var(--ha-card-border-radius, var(--ha-border-radius-lg, 12px));
                     box-shadow: var(--ha-card-box-shadow, none); }
  .lights li.light.on { --tile-color: var(--light-color, var(--orb-light-color)); }
  .lights li.light.unavailable { --tile-color: var(--state-unavailable-color, #bdbdbd); }
  .tile-icon { position: relative; flex-shrink: 0; display: flex; align-items: center; justify-content: center;
               width: 36px; height: 36px; color: var(--tile-color); --mdc-icon-size: 24px; }
  .tile-icon::before { content: ""; position: absolute; inset: 0; background: var(--tile-color); opacity: 0.2;
                       border-radius: var(--ha-tile-icon-border-radius, var(--ha-border-radius-pill, 9999px)); }
  .tile-icon ha-icon { display: flex; position: relative; }
  .tile-icon .candle-icon { position: absolute; top: -3px; inset-inline-end: -3px; width: 16px; height: 16px;
                            align-items: center; justify-content: center; border-radius: 50%; --mdc-icon-size: 12px;
                            background: var(--orange-color, #ff9800); color: #fff; }
  .tile-icon .candle-icon, .candle-toggle.on ha-icon, .candle-toggle.mixed ha-icon { animation: flicker 1.6s infinite; }
  @keyframes flicker { 0%, 100% { opacity: 1; } 30% { opacity: 0.6; } 45% { opacity: 0.9; } 70% { opacity: 0.5; } }
  @media (prefers-reduced-motion: reduce) { ha-icon { animation: none !important; } }
  .tile-info { flex: 1; min-width: 0; display: flex; flex-direction: column; }
  .tile-info .name { font-weight: var(--orb-medium); line-height: 20px; letter-spacing: 0.1px; }
  .tile-info .state { font-size: var(--ha-font-size-s, 12px); line-height: 16px; letter-spacing: 0.4px; }
  .lights li.area { grid-column: 1 / -1; display: flex; align-items: center; gap: 8px; padding: 0 9px 0 4px;
                    font-weight: var(--orb-medium); color: var(--secondary-text-color); }
  .lights li.area .name { flex: 1; min-width: 0; }
  .lights li.area .area-count { font-weight: var(--ha-font-weight-normal, 400); font-size: var(--ha-font-size-s, 12px); }
  .lights li.note { grid-column: 1 / -1; }

  /* Controls: card features, as under a light's tile. */
  .controls { margin-top: 16px; display: flex; flex-direction: column; gap: 12px; container-type: inline-size; }
  .buttons { display: flex; gap: 12px; }
  .control-button { position: relative; isolation: isolate; overflow: hidden; box-sizing: border-box; flex: 1; min-width: 0;
                    height: var(--orb-control-height); padding: 0 12px; border: none; background: none;
                    border-radius: var(--orb-radius); color: var(--primary-text-color); font-weight: var(--orb-medium);
                    --button-color: var(--disabled-color, #bdbdbd); --button-opacity: 0.2; }
  .control-button::before { content: ""; position: absolute; z-index: -1; inset: 0; background: var(--button-color);
                            opacity: var(--button-opacity); pointer-events: none;
                            transition: background-color 180ms ease-in-out, opacity 180ms ease-in-out; }
  @media (hover: hover) { .control-button:hover:not(:disabled) { --button-opacity: 0.32; } }
  .control-button:active:not(:disabled) { --button-opacity: 0.45; }
  .control-button:focus-visible { outline: 2px solid var(--primary-color); outline-offset: 0; }
  .control-button:disabled { color: var(--disabled-text-color); cursor: not-allowed; }
  .control { display: flex; flex-direction: column; gap: 4px; }
  .control-label { display: flex; justify-content: space-between; padding: 0 4px; line-height: 20px; }
  .control-label .value { color: var(--secondary-text-color); }

  /* The range input is invisible and does the work; the bar shows its value.
     The thumb is as wide as the bar's minimum, so the handle follows the pointer. */
  .slider { --slider-color: var(--orb-light-color); --handle: 14.5px; position: relative; display: block; overflow: hidden;
            height: var(--orb-control-height); border-radius: var(--orb-radius); transform: translateZ(0); }
  .slider::before { content: ""; position: absolute; inset: 0; background: var(--slider-color); opacity: 0.2; }
  .slider-bar { position: absolute; top: 0; bottom: 0; inset-inline-start: 0; pointer-events: none;
                width: calc(var(--value, 0) * (100% - var(--handle)) + var(--handle));
                background: var(--slider-color); border-radius: min(var(--orb-radius), var(--ha-border-radius-md, 8px)); }
  .slider-bar::after { content: ""; position: absolute; top: 25%; inset-inline-end: 5.25px; width: 4px; height: 50%;
                       border-radius: 4px; background: #fff; }
  .slider input { position: absolute; inset: 0; width: 100%; height: 100%; margin: 0; opacity: 0; cursor: pointer;
                  appearance: none; -webkit-appearance: none; touch-action: pan-y; }
  .slider input::-webkit-slider-runnable-track { height: 100%; }
  .slider input::-webkit-slider-thumb { appearance: none; -webkit-appearance: none; width: 14.5px; height: 100%; }
  .slider input::-moz-range-thumb { width: 14.5px; height: 100%; border: none; }
  .slider:has(input:focus-visible) { box-shadow: 0 0 0 2px var(--primary-color); }
  .slider:has(input:disabled) { --slider-color: var(--disabled-color, #bdbdbd); }
  .slider input:disabled { cursor: not-allowed; }

  .swatches { display: grid; grid-template-columns: repeat(10, 1fr); gap: 8px; }
  @container (max-width: 380px) { .swatches { grid-template-columns: repeat(5, 1fr); } }
  .swatch { position: relative; box-sizing: border-box; height: var(--orb-control-height); padding: 0; border: none;
            border-radius: var(--orb-radius); cursor: pointer; background: var(--swatch);
            box-shadow: inset 0 0 0 1px rgba(127, 127, 127, 0.25);
            transition: transform 180ms ease-in-out, box-shadow 180ms ease-in-out; }
  .swatch:active:not(:disabled):not(:has(input:disabled)) { transform: scale(1.1); }
  .swatch:focus-visible, .swatch.custom:has(input:focus-visible) {
    outline: 2px solid var(--primary-color); outline-offset: 2px; }
  .swatch[aria-pressed="true"], .swatch.custom.selected {
    box-shadow: inset 0 0 0 1px rgba(127, 127, 127, 0.25), 0 0 0 2px var(--card-background-color),
                0 0 0 4px var(--primary-color); }
  .swatch.custom { background: conic-gradient(#ff3b30, #ffd60a, #34c759, #32ade6, #0a84ff,
                                              #af52de, #ff3787, #ff3b30); }
  .swatch.custom.selected { background:
      radial-gradient(circle, var(--custom-color) 0 42%, transparent 44%),
      conic-gradient(#ff3b30, #ffd60a, #34c759, #32ade6, #0a84ff, #af52de, #ff3787, #ff3b30); }
  .swatch:disabled, .swatch.custom:has(input:disabled) { filter: grayscale(1) opacity(0.5); cursor: not-allowed; }
  /* The native picker sits invisibly over the rainbow swatch and opens on click. */
  .swatch.custom input { position: absolute; inset: 0; width: 100%; height: 100%; margin: 0; padding: 0;
                         border: none; opacity: 0; cursor: inherit; }

  .candle-toggle { flex: none; width: 100%; display: flex; align-items: center; gap: 8px; text-align: start; --mdc-icon-size: 20px; }
  .candle-toggle ha-icon { display: flex; }
  .candle-toggle .candle-label { flex: 1; }
  .candle-toggle .candle-status { font-weight: var(--ha-font-weight-normal, 400); color: var(--secondary-text-color); }
  .candle-toggle.on, .candle-toggle.mixed { --button-color: var(--orb-light-color); }
  .candle-toggle.on ha-icon, .candle-toggle.mixed ha-icon { color: var(--orange-color, #ff9800); }
  .candle-toggle.on { --button-opacity: 0.35; }
  .candle-toggle:disabled .candle-status { color: inherit; }
  .candle-settings { display: flex; flex-direction: column; gap: 12px; }
  [hidden] { display: none !important; }
`;

class OrbControlCard extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._selected = new Set();
    this._candles = new Set();
    this._candleRanges = {};
    this._candleFlicker = {};
    this._entityIds = [];
    this._groups = [];
    this._options = [];
    this._activeOption = 0;
    this._pickerOpen = false;
    this._filter = "";
    this._presets = [];
    this._built = false;
  }

  static getStubConfig() {
    return { title: "Orb Control" };
  }

  setConfig(config) {
    if (config.selection !== undefined && (typeof config.selection !== "string" || !config.selection)) {
      throw new Error("'selection' must be a non-empty string");
    }
    if (config.entities !== undefined) {
      if (!Array.isArray(config.entities)) {
        throw new Error("'entities' must be a list of light entity IDs");
      }
      const invalid = config.entities.filter(
        (id) => typeof id !== "string" || !id.startsWith("light.")
      );
      if (invalid.length) {
        throw new Error(`Not light entities: ${invalid.join(", ")}`);
      }
    }
    const key = config.selection || "default";
    if (key !== this._key) {
      this._unwatchSelection();
      this._selected = new Set();
    }
    this._key = key;
    this._config = { title: "Orb Control", ...config };
    this._entityIds = [];
    this._built = false;
    this._render();
  }

  set hass(hass) {
    this._hass = hass;
    this._render();
  }

  connectedCallback() {
    this._render();
  }

  disconnectedCallback() {
    this._unwatchSelection();
    this._unsubscribe("_candleSub");
    this._unsubscribe("_presetSub");
  }

  getCardSize() {
    return 4 + Math.min(this._entityIds.length, 8);
  }

  // ---- rendering -------------------------------------------------------

  _render() {
    if (!this._config || !this._hass) return;
    if (!this._built) this._build();
    this._subscribe();

    this._entityIds = this._candidateIds();
    this._groups = this._groupLights(this._targets());
    // Rebuild rows only when what's listed changes (lights, areas,
    // selection); otherwise just refresh states in place.
    const signature = JSON.stringify([
      this._entityIds.some((id) => this._areaId(id)),
      this._groups.map((g) => [g.key, g.name, g.ids]),
    ]);
    if (signature !== this._listSignature) {
      this._listSignature = signature;
      this._renderList();
    }
    this._updateList();
    this._renderAreas();
    this._renderResults();
    this._renderPresets();
    this._updateControls();
  }

  _build() {
    const root = this.shadowRoot;
    root.innerHTML = `
      <style>${STYLE}</style>
      <ha-card>
        <div class="header"><span class="title"></span><span class="count"></span></div>
        <div class="presets" hidden>
          <span class="presets-title" id="presets-title">Presets</span>
          <ul class="preset-list" aria-labelledby="presets-title"></ul>
          <button class="button save-preset" aria-expanded="false">Save as preset</button>
        </div>
        <form class="preset-form" hidden>
          <input class="preset-name" type="text" maxlength="${PRESET_NAME_MAX}" required
                 placeholder="Preset name" aria-label="Preset name" autocomplete="off">
          <button type="submit" class="button accent">Save</button>
          <button type="button" class="button cancel">Cancel</button>
          <div class="preset-hint" id="preset-hint"></div>
        </form>
        <div class="notice" role="status" hidden>
          <span class="notice-text"></span><button class="button undo" hidden>Undo</button>
        </div>
        <div class="areas" role="group" aria-label="Areas" hidden></div>
        <div class="picker">
          <ha-icon class="search-icon" icon="mdi:magnify"></ha-icon>
          <input class="search" type="search" placeholder="Add lights or areas"
                 aria-label="Add lights or areas" autocomplete="off" role="combobox"
                 aria-autocomplete="list" aria-expanded="false" aria-controls="results">
          <ul class="results" id="results" role="listbox" aria-label="Matching lights and areas"
              hidden></ul>
        </div>
        <div class="selected-header">
          <span class="selected-title">Selected</span>
          <button class="button clear" hidden>Clear all</button>
        </div>
        <ul class="lights"></ul>
        <div class="empty" hidden>No lights found.</div>
        <div class="controls">
          <div class="buttons">
            <button class="control-button" data-service="turn_on">On</button>
            <button class="control-button" data-service="turn_off">Off</button>
            <button class="control-button" data-service="toggle">Toggle</button>
          </div>
          <div class="control">
            <div class="control-label"><span id="color-label">Color</span></div>
            <div class="swatches" role="group" aria-labelledby="color-label">
              ${COLOR_PRESETS.map(
                (preset, index) => `
                <button class="swatch" data-preset="${index}" aria-pressed="false"
                        title="${preset.name}" aria-label="${preset.name}"
                        style="--swatch: ${rgbToCss(presetRgb(preset))}"></button>`
              ).join("")}
              <label class="swatch custom" title="Custom color">
                <input class="color" type="color" value="#ffffff" aria-label="Custom color">
              </label>
            </div>
          </div>
          <label class="control brightness-row">
            <span class="control-label"><span>Brightness</span><span class="value brightness-value">100%</span></span>
            <span class="slider">
              <input class="brightness" type="range" min="1" max="100" value="100">
              <span class="slider-bar"></span>
            </span>
          </label>
          <button class="control-button candle-toggle" aria-pressed="false" aria-controls="candle-settings">
            <ha-icon icon="mdi:candle"></ha-icon><span class="candle-label">Candle</span>
            <span class="candle-status">Off</span>
          </button>
          <div class="candle-settings" id="candle-settings" hidden>
            <label class="control">
              <span class="control-label"><span>Candle low</span><span class="value candle-low-value">30%</span></span>
              <span class="slider">
                <input class="candle-low" type="range" min="1" max="100" value="30">
                <span class="slider-bar"></span>
              </span>
            </label>
            <label class="control">
              <span class="control-label"><span>Candle high</span><span class="value candle-high-value">70%</span></span>
              <span class="slider">
                <input class="candle-high" type="range" min="1" max="100" value="70">
                <span class="slider-bar"></span>
              </span>
            </label>
            <label class="control" title="Average seconds between candle brightness changes">
              <span class="control-label"><span>Interval</span><span class="value candle-interval-value">${MIN_INTERVAL.toFixed(1)} s</span></span>
              <span class="slider">
                <input class="candle-interval" type="range" min="${MIN_INTERVAL}" max="10" step="0.1" value="${MIN_INTERVAL}">
                <span class="slider-bar"></span>
              </span>
            </label>
            <label class="control" title="Chance at each change of a gust dimming the candle">
              <span class="control-label"><span>Gust chance</span><span class="value candle-gust-value">10%</span></span>
              <span class="slider">
                <input class="candle-gust" type="range" min="0" max="100" value="10">
                <span class="slider-bar"></span>
              </span>
            </label>
          </div>
        </div>
        <div class="error" hidden></div>
        <div class="version"></div>
      </ha-card>
    `;
    root.querySelector(".title").textContent = this._config.title;
    this._listSignature = null;
    this._areasSignature = null;

    root.querySelector(".areas").addEventListener("click", (ev) => {
      const area = ev.target.closest(".area-tile")?.dataset.area;
      if (area !== undefined) this._toggleArea(area);
    });

    const search = root.querySelector(".search");
    search.value = this._filter;
    search.addEventListener("input", () => {
      this._filter = search.value;
      this._pickerOpen = true;
      this._activeOption = 0;
      this._renderResults();
    });
    search.addEventListener("focus", () => {
      this._pickerOpen = true;
      this._renderResults();
    });
    search.addEventListener("blur", () => {
      this._pickerOpen = false;
      this._renderResults();
    });
    search.addEventListener("keydown", (ev) => this._onSearchKey(ev));

    const results = root.querySelector(".results");
    // Pick on mousedown and keep focus in the search box. A click would
    // blur the box, closing the list, and state updates may redraw it.
    results.addEventListener("mousedown", (ev) => {
      ev.preventDefault();
      const index = ev.target.closest("li.option")?.dataset.index;
      if (ev.button === 0 && index !== undefined) this._pick(Number(index));
    });
    results.addEventListener("mousemove", (ev) => {
      const index = ev.target.closest("li.option")?.dataset.index;
      if (index !== undefined && Number(index) !== this._activeOption) {
        this._activeOption = Number(index);
        this._highlight(false);
      }
    });

    root.querySelector(".lights").addEventListener("click", (ev) => {
      const button = ev.target.closest("button.remove");
      if (!button) return;
      const buttons = [...root.querySelectorAll(".lights button.remove")];
      const position = buttons.indexOf(button);
      const hadFocus = root.activeElement === button;
      // An area's button removes every selected light listed under it.
      const { entityId, area } = button.dataset;
      const ids =
        area !== undefined ? this._groups.find((g) => g.key === area)?.ids || [] : [entityId];
      for (const id of ids) this._selected.delete(id);
      this._saveSelection();
      this._render();
      // The button is gone: keep keyboard focus in the list, or the search box.
      if (hadFocus) {
        const remaining = root.querySelectorAll(".lights button.remove");
        (remaining[Math.min(position, remaining.length - 1)] || search).focus();
      }
    });

    root.querySelector(".clear").addEventListener("click", () => {
      // Only this card's lights: lights other cards show stay selected.
      for (const id of this._entityIds) this._selected.delete(id);
      this._saveSelection();
      this._render();
      search.focus();
    });

    root.querySelector(".buttons").addEventListener("click", (ev) => {
      const service = ev.target.closest("button")?.dataset.service;
      if (service) this._callLights(service);
    });

    const brightness = root.querySelector(".brightness");
    const brightnessValue = root.querySelector(".brightness-value");
    brightness.addEventListener("input", () => {
      brightnessValue.textContent = `${brightness.value}%`;
    });
    brightness.addEventListener("change", () => {
      this._callLights("turn_on", { brightness_pct: Number(brightness.value) });
    });

    root.querySelector(".swatches").addEventListener("click", (ev) => {
      const preset = COLOR_PRESETS[ev.target.closest("button[data-preset]")?.dataset.preset];
      if (!preset) return;
      this._callLights(
        "turn_on",
        preset.kelvin ? { color_temp_kelvin: preset.kelvin } : { rgb_color: preset.rgb }
      );
    });

    root.querySelector(".color").addEventListener("change", (ev) => {
      this._callLights("turn_on", { rgb_color: hexToRgb(ev.target.value) });
    });

    root.querySelector(".candle-toggle").addEventListener("click", () => {
      const targets = this._targets();
      const allOn = targets.length > 0 && targets.every((id) => this._candles.has(id));
      this._setCandle(!allOn);
    });

    for (const input of root.querySelectorAll(".candle-low, .candle-high")) {
      input.addEventListener("input", () => {
        this._draggingRange = true;
        this._onRangeInput(input);
      });
      input.addEventListener("change", () => {
        this._draggingRange = false;
        this._setCandleRange();
      });
    }

    for (const input of root.querySelectorAll(".candle-interval, .candle-gust")) {
      input.addEventListener("input", () => {
        this._draggingFlicker = true;
        this._onFlickerInput();
      });
      input.addEventListener("change", () => {
        this._draggingFlicker = false;
        this._setCandleFlicker(input.classList.contains("candle-gust") ? "gust" : "interval");
      });
    }

    // After the sliders' own handlers, which may move each other.
    root.querySelector(".controls").addEventListener("input", () => this._updateSliders());

    this._bindPresets();
    this._showVersion();
    this._built = true;
  }

  _renderList() {
    const root = this.shadowRoot;
    const list = root.querySelector(".lights");
    // Show area headings if any of the card's lights has an area (judged on
    // all lights, so headings don't come and go as lights are added).
    const grouped = this._entityIds.some((id) => this._areaId(id));
    const rows = [];
    if (this._entityIds.length && !this._groups.length) {
      rows.push(
        buildTextRow(
          "note",
          grouped
            ? "No lights selected. Press an area or search above to add lights."
            : "No lights selected. Search above to add lights."
        )
      );
    }
    for (const group of this._groups) {
      if (grouped) rows.push(buildAreaRow(group));
      for (const id of group.ids) rows.push(buildLightRow(id));
    }
    list.replaceChildren(...rows);
    root.querySelector(".empty").hidden = this._entityIds.length > 0;
  }

  _updateList() {
    const root = this.shadowRoot;
    for (const li of root.querySelectorAll(".lights li.light")) {
      const id = li.dataset.entityId;
      const stateObj = this._hass.states[id];
      const name = this._name(id);
      li.querySelector(".name").textContent = name;
      li.querySelector(".state").textContent = describeState(stateObj);
      const icon = this._hass.entities?.[id]?.icon || stateObj?.attributes.icon || "mdi:lightbulb";
      const iconEl = li.querySelector(".light-icon");
      if (iconEl.getAttribute("icon") !== icon) iconEl.setAttribute("icon", icon);
      const rgb = stateObj?.attributes.rgb_color;
      if (rgb) li.style.setProperty("--light-color", rgbToCss(tileColor(rgb)));
      else li.style.removeProperty("--light-color");
      li.classList.toggle("on", stateObj?.state === "on");
      li.classList.toggle("unavailable", !stateObj || stateObj.state === "unavailable");
      li.querySelector(".candle-icon").hidden = !this._candles.has(id);
      li.querySelector(".remove").setAttribute("aria-label", `Remove ${name}`);
    }
    for (const li of root.querySelectorAll(".lights li.area")) {
      const group = this._groups.find((g) => g.key === li.dataset.area);
      if (!group) continue;
      const total = group.ids.length;
      li.querySelector(".name").textContent = group.name;
      li.querySelector(".area-count").textContent = `${total} ${total === 1 ? "light" : "lights"}`;
      li.querySelector(".remove").setAttribute(
        "aria-label",
        group.key ? `Remove all lights in ${group.name}` : "Remove all lights with no area"
      );
    }
    const count = this._groups.reduce((n, g) => n + g.ids.length, 0);
    root.querySelector(".selected-title").textContent = count ? `Selected (${count})` : "Selected";
    root.querySelector(".clear").hidden = count === 0;
    root.querySelector(".save-preset").disabled = count === 0;
    if (!count) this._closePresetForm(false);
  }

  /** The area buttons: one for each area that has any of the card's lights. */
  _renderAreas() {
    const root = this.shadowRoot;
    const container = root.querySelector(".areas");
    const areas = this._lightAreas();
    // Rebuild only when the areas change, so a button keeps keyboard focus.
    const signature = JSON.stringify(areas.map((a) => [a.key, a.name, a.icon]));
    if (signature !== this._areasSignature) {
      this._areasSignature = signature;
      container.replaceChildren(...areas.map((area) => buildAreaTile(area)));
      container.hidden = areas.length === 0;
    }
    areas.forEach(({ name, ids }, index) => {
      const tile = container.children[index];
      const total = ids.length;
      const count = ids.filter((id) => this._selected.has(id)).length;
      const lights = `${total} ${total === 1 ? "light" : "lights"}`;
      const status = count && count < total ? `${count} of ${total}` : lights;
      tile.querySelector(".area-selected").textContent = status;
      tile.setAttribute("aria-pressed", count === total ? "true" : count ? "mixed" : "false");
      tile.setAttribute("aria-label", `${name}, ${count && count < total ? `${status} lights selected` : lights}`);
      tile.title = this._onlySelected(ids)
        ? `Remove all lights in ${name}`
        : `Select only the lights in ${name}`;
    });
  }

  /**
   * Select an area's lights in place of the card's other lights, or remove
   * them if they're exactly what's selected. Lights other cards show stay.
   */
  _toggleArea(key) {
    const ids = this._lightAreas().find((a) => a.key === key)?.ids;
    if (!ids) return;
    const remove = this._onlySelected(ids);
    for (const id of this._entityIds) this._selected.delete(id);
    if (!remove) for (const id of ids) this._selected.add(id);
    this._saveSelection();
    this._render();
  }

  /** Whether these are exactly the card's selected lights. */
  _onlySelected(ids) {
    return this._targets().length === ids.length && ids.every((id) => this._selected.has(id));
  }

  /** Show, hide or refresh the search results under the search box. */
  _renderResults() {
    const root = this.shadowRoot;
    const search = root.querySelector(".search");
    const list = root.querySelector(".results");
    const typed = this._filter.trim();
    const open = Boolean(this._pickerOpen && typed);
    this._options = open ? this._matches(typed.toLowerCase()) : [];
    this._activeOption = Math.min(this._activeOption, Math.max(0, this._options.length - 1));
    const signature = JSON.stringify([
      open,
      typed,
      this._options.map((o) => [o.type, o.key, o.name, o.detail, o.ids]),
    ]);
    if (signature !== this._resultsSignature) {
      this._resultsSignature = signature;
      list.hidden = !open;
      search.setAttribute("aria-expanded", String(open));
      const rows = this._options.map((option, index) => buildOptionRow(option, index));
      if (open && !rows.length) {
        const query = typed.toLowerCase();
        const taken = this._targets().some(
          (id) =>
            this._lightMatches(id, query) ||
            this._areaName(this._areaId(id)).toLowerCase().includes(query)
        );
        rows.push(
          buildTextRow(
            "note",
            taken
              ? `Everything matching "${typed}" is already selected.`
              : `No lights or areas match "${typed}".`
          )
        );
      }
      list.replaceChildren(...rows);
    }
    this._highlight(false);
  }

  /** Mark the keyboard/mouse-highlighted result; `scroll` brings it into view. */
  _highlight(scroll) {
    const root = this.shadowRoot;
    for (const li of root.querySelectorAll(".results li.option")) {
      const active = Number(li.dataset.index) === this._activeOption;
      li.classList.toggle("active", active);
      li.setAttribute("aria-selected", String(active));
      if (active && scroll) li.scrollIntoView({ block: "nearest" });
    }
    const search = root.querySelector(".search");
    if (this._options.length) {
      search.setAttribute("aria-activedescendant", `option-${this._activeOption}`);
    } else {
      search.removeAttribute("aria-activedescendant");
    }
  }

  _onSearchKey(ev) {
    if (ev.key === "ArrowDown" || ev.key === "ArrowUp") {
      ev.preventDefault();
      this._pickerOpen = true;
      this._renderResults();
      const count = this._options.length;
      if (!count) return;
      const step = ev.key === "ArrowDown" ? 1 : -1;
      this._activeOption = (this._activeOption + step + count) % count;
      this._highlight(true);
    } else if (ev.key === "Enter") {
      if (this._pickerOpen && this._options.length) {
        ev.preventDefault();
        this._pick(this._activeOption);
      }
    } else if (ev.key === "Escape" && this._pickerOpen && this._filter.trim()) {
      // First Escape closes the results; a second clears the box.
      ev.preventDefault();
      ev.stopPropagation();
      this._pickerOpen = false;
      this._renderResults();
    }
  }

  /** Add a search result (a light, or every unselected light in an area). */
  _pick(index) {
    const option = this._options[index];
    if (!option) return;
    for (const id of option.ids) this._selected.add(id);
    this._filter = "";
    this._activeOption = 0;
    this.shadowRoot.querySelector(".search").value = "";
    this._saveSelection();
    this._render();
  }

  _updateControls() {
    const targets = this._targets();
    const count = targets.length;
    const root = this.shadowRoot;
    root.querySelector(".count").textContent =
      `${count} of ${this._entityIds.length} selected`;
    for (const el of root.querySelectorAll(".controls button, .controls input")) {
      el.disabled = count === 0;
    }

    this._updateSwatches(targets);

    // Candle toggle: on if every selected light runs the effect.
    const active = targets.filter((id) => this._candles.has(id)).length;
    const allOn = count > 0 && active === count;
    const toggle = root.querySelector(".candle-toggle");
    toggle.classList.toggle("on", allOn);
    toggle.classList.toggle("mixed", active > 0 && !allOn);
    toggle.setAttribute("aria-pressed", allOn ? "true" : active ? "mixed" : "false");
    toggle.title = allOn
      ? "Stop the candle effect on the selected lights"
      : "Start the candle effect on the selected lights";
    const status = allOn ? "On" : active ? `On for ${active} of ${count}` : "Off";
    root.querySelector(".candle-status").textContent = status;
    // The visible text is just the status; give screen readers the whole name.
    toggle.setAttribute("aria-label", `Candle effect: ${status}`);
    // The range, interval and gust sliders only matter while the effect runs,
    // and then they set the brightness: the plain brightness slider would only
    // be overridden at the next flicker, so it's hidden.
    root.querySelector(".candle-settings").hidden = active === 0;
    root.querySelector(".brightness-row").hidden = active > 0;

    // Range sliders show the selected lights' range when they all share one.
    const ranges = targets.map((id) => this._candleRanges[id]);
    const first = ranges[0];
    const shared =
      first && ranges.every((r) => r && r.low === first.low && r.high === first.high);
    if (shared && !this._draggingRange) {
      root.querySelector(".candle-low").value = String(first.low);
      root.querySelector(".candle-high").value = String(first.high);
      this._onRangeInput(null);
    }

    // Likewise the interval and gust sliders, each on its own.
    const flicker = targets.map((id) => this._candleFlicker[id]);
    if (flicker[0] && !this._draggingFlicker) {
      for (const key of ["interval", "gust"]) {
        const value = flicker[0][key];
        if (flicker.every((f) => f && f[key] === value)) {
          root.querySelector(`.candle-${key}`).value = String(value);
        }
      }
      this._onFlickerInput();
    }
    this._updateSliders();
  }

  /** Size each slider's bar to its value. */
  _updateSliders() {
    for (const input of this.shadowRoot.querySelectorAll(".slider input")) {
      const value = (input.value - input.min) / (input.max - input.min);
      input.parentElement.style.setProperty("--value", String(value));
    }
  }

  /**
   * Ring the swatch for the selected lights' color when they share one (lights
   * that are off or can't change color don't count). A color that isn't a
   * preset shows in the middle of the rainbow swatch.
   */
  _updateSwatches(targets) {
    const root = this.shadowRoot;
    const colors = targets
      .map((id) => this._hass.states[id])
      .filter((s) => s?.state === "on" && !["onoff", "brightness"].includes(s.attributes.color_mode))
      .map((s) => s.attributes);
    const first = colors[0];
    const shared = first && colors.every((c) => sameColor(c, first)) ? first : null;
    const match = shared ? COLOR_PRESETS.findIndex((p) => presetMatches(p, shared)) : -1;
    for (const button of root.querySelectorAll("button.swatch[data-preset]")) {
      button.setAttribute("aria-pressed", String(Number(button.dataset.preset) === match));
    }
    const custom = root.querySelector(".swatch.custom");
    const customColor = shared && match === -1 && shared.rgb_color;
    custom.classList.toggle("selected", Boolean(customColor));
    if (customColor) custom.style.setProperty("--custom-color", rgbToCss(customColor));
    custom.title = customColor ? `Custom color (current: ${rgbToHex(customColor)})` : "Custom color";
  }

  // ---- data ------------------------------------------------------------

  _candidateIds() {
    const states = this._hass.states;
    if (this._config.entities) {
      return this._config.entities.filter((id) => id in states);
    }
    return Object.keys(states)
      .filter((id) => id.startsWith("light."))
      .sort((a, b) => this._name(a).localeCompare(this._name(b)));
  }

  /**
   * Search results for a lowercase query, leaving out selected lights:
   * areas whose name matches (adding their unselected lights), then lights
   * whose name or entity ID matches.
   */
  _matches(query) {
    const available = this._entityIds.filter((id) => !this._selected.has(id));
    const areas = this._groupLights(available)
      .filter((g) => g.key && g.name.toLowerCase().includes(query))
      .map((g) => ({
        type: "area",
        key: g.key,
        name: g.name,
        detail: `Adds ${g.ids.length} ${g.ids.length === 1 ? "light" : "lights"}`,
        kind: "Area",
        ids: g.ids,
      }));
    const lights = available
      .filter((id) => this._lightMatches(id, query))
      .map((id) => ({
        type: "light",
        key: id,
        name: this._name(id),
        detail: id,
        kind: this._areaId(id) ? this._areaName(this._areaId(id)) : "",
        ids: [id],
      }));
    return [...areas, ...lights];
  }

  _lightMatches(id, query) {
    return this._name(id).toLowerCase().includes(query) || id.toLowerCase().includes(query);
  }

  _areaName(areaId) {
    return areaId ? this._hass.areas?.[areaId]?.name || areaId : "No area";
  }

  /** Group lights by area: areas by name, "No area" last. */
  _groupLights(ids) {
    const groups = new Map();
    for (const id of ids) {
      const areaId = this._areaId(id) || "";
      if (!groups.has(areaId)) {
        groups.set(areaId, {
          key: areaId,
          name: this._areaName(areaId),
          ids: [],
        });
      }
      groups.get(areaId).ids.push(id);
    }
    return [...groups.values()].sort(
      (a, b) => Number(!a.key) - Number(!b.key) || a.name.localeCompare(b.name)
    );
  }

  /**
   * Areas with any of the card's lights, in the overview page's order: floor
   * by floor, then areas without a floor, each in the user's own area order.
   */
  _lightAreas() {
    const floors = Object.keys(this._hass.floors || {});
    const order = Object.keys(this._hass.areas || {});
    const floorRank = (key) => {
      const rank = floors.indexOf(this._hass.areas[key].floor_id);
      return rank === -1 ? floors.length : rank;
    };
    return this._groupLights(this._entityIds)
      .filter((g) => this._hass.areas?.[g.key])
      .map((g) => ({ ...g, icon: this._hass.areas[g.key].icon || "mdi:texture-box" }))
      .sort((a, b) => floorRank(a.key) - floorRank(b.key) || order.indexOf(a.key) - order.indexOf(b.key));
  }

  /** The light's area, or its device's area if the light has none of its own. */
  _areaId(id) {
    const entry = this._hass.entities?.[id];
    if (!entry) return null;
    return entry.area_id || this._hass.devices?.[entry.device_id]?.area_id || null;
  }

  _name(id) {
    return this._hass.states[id]?.attributes.friendly_name || id;
  }

  /** Selected lights that still exist; stale saved IDs are ignored. */
  _targets() {
    return this._entityIds.filter((id) => this._selected.has(id));
  }

  async _callLights(service, data = {}) {
    const targets = this._targets();
    if (!targets.length) return;
    this._showError(null);
    try {
      await this._hass.callService("light", service, data, { entity_id: targets });
    } catch (err) {
      this._showError(`Failed to update lights: ${err?.message || err}`);
    }
  }

  // ---- selection (this browser) and candle effects (the integration) -------

  _subscribe() {
    if (!this._hass || !this.isConnected) return;
    this._checkVersion();
    if (!this._selectionUnwatch) {
      this._selected = new Set(loadSelection(this._key));
      this._selectionUnwatch = watchSelection(this._key, (ids) => {
        this._selected = new Set(ids);
        this._render();
      });
    }
    this._subscribeTo(
      "_candleSub",
      { type: CANDLE_WS_PREFIX + "subscribe" },
      (msg) => {
        this._candles = new Set(msg.entity_ids);
        this._candleRanges = msg.ranges || {};
        this._candleFlicker = msg.flicker || {};
      },
      "Couldn't load candle effects"
    );
    this._subscribeTo(
      "_presetSub",
      { type: PRESETS_WS_PREFIX + "subscribe" },
      (msg) => {
        this._presets = msg.presets;
      },
      "Couldn't load presets"
    );
    importLegacyPresets(this._hass).catch((err) => {
      this._showError(`Couldn't move this browser's presets to your account: ${err?.message || err}`);
    });
  }

  /** Show the card's version, and say so if Home Assistant runs a different one. */
  async _checkVersion() {
    if (this._versionChecked) return;
    this._versionChecked = true;
    try {
      const { version } = await this._hass.callWS({ type: "orb_control/info" });
      this._serverVersion = version;
      if (this._built) this._showVersion();
    } catch {
      // Integration older than this card, or not set up: just show our version.
    }
  }

  _showVersion() {
    const serverVersion = this._serverVersion;
    const el = this.shadowRoot.querySelector(".version");
    const mismatch = serverVersion && serverVersion !== CARD_VERSION;
    el.classList.toggle("mismatch", Boolean(mismatch));
    el.textContent = mismatch
      ? `This card is v${CARD_VERSION} but the Orb Control integration is ` +
        `v${serverVersion}. Restart Home Assistant if you just updated, ` +
        `then refresh this page (Ctrl+Shift+R).`
      : `Orb Control v${CARD_VERSION}`;
  }

  /** Subscribe once; `field` holds the pending unsubscribe promise. */
  _subscribeTo(field, message, onMessage, errorText) {
    if (this[field]) return;
    // Claim the slot before subscribing: the first message re-renders, which
    // calls back into here, and must not start a second subscription.
    let settle;
    const promise = new Promise((resolve, reject) => (settle = { resolve, reject }));
    this[field] = promise;
    this._hass.connection
      .subscribeMessage((msg) => {
        onMessage(msg);
        this._render();
      }, message)
      .then(settle.resolve, settle.reject);
    promise.catch((err) => {
      if (this[field] === promise) this[field] = null;
      this._showError(
        `${errorText}. Is the Orb Control integration set up? (${err?.message || err})`
      );
    });
  }

  _unsubscribe(field) {
    const promise = this[field];
    this[field] = null;
    promise?.then((unsub) => unsub()).catch(() => {});
  }

  /** Keep low below high while dragging, and show the values. */
  _onRangeInput(input) {
    const root = this.shadowRoot;
    const low = root.querySelector(".candle-low");
    const high = root.querySelector(".candle-high");
    let lo = Number(low.value);
    let hi = Number(high.value);
    if (lo >= hi) {
      // Push the other end along, keeping both within 1-100.
      if (input === low) {
        hi = Math.min(100, lo + 1);
        lo = hi - 1;
      } else {
        lo = Math.max(1, hi - 1);
        hi = lo + 1;
      }
      low.value = String(lo);
      high.value = String(hi);
    }
    root.querySelector(".candle-low-value").textContent = `${low.value}%`;
    root.querySelector(".candle-high-value").textContent = `${high.value}%`;
  }

  _rangeValues() {
    return {
      low: Number(this.shadowRoot.querySelector(".candle-low").value),
      high: Number(this.shadowRoot.querySelector(".candle-high").value),
    };
  }

  /** Apply the range sliders to every selected light. */
  async _setCandleRange() {
    const targets = this._targets();
    if (!targets.length) return;
    this._showError(null);
    try {
      await this._hass.callWS({
        type: CANDLE_WS_PREFIX + "range",
        entity_id: targets,
        ...this._rangeValues(),
      });
    } catch (err) {
      this._showError(`Failed to change the candle range: ${err?.message || err}`);
    }
  }

  _onFlickerInput() {
    const root = this.shadowRoot;
    root.querySelector(".candle-interval-value").textContent =
      `${Number(root.querySelector(".candle-interval").value).toFixed(1)} s`;
    root.querySelector(".candle-gust-value").textContent =
      `${root.querySelector(".candle-gust").value}%`;
  }

  _flickerValues() {
    return {
      interval: Number(this.shadowRoot.querySelector(".candle-interval").value),
      gust: Number(this.shadowRoot.querySelector(".candle-gust").value),
    };
  }

  /** Apply the interval or gust slider (`key`) to every selected light. */
  async _setCandleFlicker(key) {
    const targets = this._targets();
    if (!targets.length) return;
    this._showError(null);
    try {
      await this._hass.callWS({
        type: CANDLE_WS_PREFIX + "flicker",
        entity_id: targets,
        [key]: this._flickerValues()[key],
      });
    } catch (err) {
      this._showError(`Failed to change the candle ${key}: ${err?.message || err}`);
    }
  }

  /** Start (with the slider settings) or stop the effect on every selected light. */
  async _setCandle(enabled) {
    const targets = this._targets();
    if (!targets.length) return;
    this._showError(null);
    try {
      const result = await this._hass.callWS({
        type: CANDLE_WS_PREFIX + "set",
        entity_id: targets,
        enabled,
        ...(enabled ? { ...this._rangeValues(), ...this._flickerValues() } : {}),
      });
      const skipped = Object.entries(result?.skipped || {});
      if (skipped.length) {
        const reasons = { not_supported: "not dimmable", not_found: "not found" };
        this._showError(
          "Candle effect not started for " +
            skipped
              .map(([id, code]) => `${this._name(id)} (${reasons[code] || code})`)
              .join(", ")
        );
      }
    } catch (err) {
      this._showError(`Failed to change the candle effect: ${err?.message || err}`);
    }
  }

  _saveSelection() {
    this._updateControls();
    const stored = saveSelection(this._key, [...this._selected]);
    this._showError(
      stored
        ? null
        : "This browser won't let the card save the selection, so it will be lost when the page reloads."
    );
  }

  _unwatchSelection() {
    this._selectionUnwatch?.();
    this._selectionUnwatch = null;
  }

  // ---- presets ----------------------------------------------------------

  _bindPresets() {
    const root = this.shadowRoot;
    const form = root.querySelector(".preset-form");
    const input = root.querySelector(".preset-name");
    const toggle = root.querySelector(".save-preset");

    toggle.addEventListener("click", () => {
      if (form.hidden) this._openPresetForm();
      else this._closePresetForm(true);
    });
    root.querySelector(".preset-form .cancel").addEventListener("click", () => {
      this._closePresetForm(true);
    });
    input.addEventListener("input", () => this._updatePresetHint());
    form.addEventListener("keydown", (ev) => {
      if (ev.key === "Escape") {
        ev.stopPropagation();
        this._closePresetForm(true);
      }
    });
    form.addEventListener("submit", (ev) => {
      ev.preventDefault();
      this._savePreset(input.value.trim());
    });

    root.querySelector(".preset-list").addEventListener("click", (ev) => {
      const apply = ev.target.closest("button.apply");
      const remove = ev.target.closest("button.remove");
      if (apply) this._applyPreset(apply.dataset.preset);
      else if (remove) this._deletePreset(remove.dataset.preset);
    });
    root.querySelector(".notice .undo").addEventListener("click", () => {
      const undo = this._noticeUndo;
      this._showNotice(null);
      undo?.();
    });
  }

  _openPresetForm() {
    const root = this.shadowRoot;
    root.querySelector(".preset-form").hidden = false;
    root.querySelector(".save-preset").setAttribute("aria-expanded", "true");
    const input = root.querySelector(".preset-name");
    input.value = "";
    input.setAttribute("aria-describedby", "preset-hint");
    this._updatePresetHint();
    input.focus();
  }

  _closePresetForm(focusButton) {
    const root = this.shadowRoot;
    const form = root.querySelector(".preset-form");
    if (form.hidden) return;
    form.hidden = true;
    const toggle = root.querySelector(".save-preset");
    toggle.setAttribute("aria-expanded", "false");
    if (focusButton) toggle.focus();
  }

  _updatePresetHint() {
    const root = this.shadowRoot;
    const name = root.querySelector(".preset-name").value.trim();
    const count = this._targets().length;
    const existing = name && this._presets.find((p) => samePresetName(p.name, name));
    root.querySelector(".preset-hint").textContent = existing
      ? `Replaces the saved preset "${existing.name}".`
      : `Saves the ${count} selected ${count === 1 ? "light" : "lights"} with their on/off state, ` +
        "brightness, color and candle effect.";
  }

  /** What a preset stores for one light: how it is right now. */
  _snapshot(id) {
    const stateObj = this._hass.states[id];
    if (!stateObj || !["on", "off"].includes(stateObj.state)) return { state: null };
    const attrs = stateObj.attributes;
    const settings = { state: stateObj.state };
    if (stateObj.state === "on") {
      if (attrs.brightness != null) settings.brightness = attrs.brightness;
      if (attrs.color_mode === "color_temp" && attrs.color_temp_kelvin) {
        settings.color_temp_kelvin = attrs.color_temp_kelvin;
      } else if (attrs.rgb_color && !["onoff", "brightness", "white"].includes(attrs.color_mode)) {
        settings.rgb_color = attrs.rgb_color;
      }
    }
    if (this._candles.has(id)) {
      settings.candle = { ...this._candleRanges[id], ...this._candleFlicker[id] };
    }
    return settings;
  }

  /**
   * Show a change to the preset list straight away, then send it to Home
   * Assistant. The subscription brings the saved list back; if the request
   * fails, the old list comes back and the error shows.
   */
  async _changePresets(list, message, errorText) {
    const before = this._presets;
    this._presets = list;
    this._render();
    try {
      await this._hass.callWS(message);
      return true;
    } catch (err) {
      if (this._presets === list) {
        this._presets = before;
        this._render();
      }
      this._showError(`${errorText}: ${err?.message || err}`);
      return false;
    }
  }

  async _savePreset(name) {
    const targets = this._targets();
    if (!name || !targets.length) return;
    name = name.slice(0, PRESET_NAME_MAX);
    const lights = {};
    for (const id of targets) lights[id] = this._snapshot(id);
    const preset = { name, saved: new Date().toISOString(), lights };
    this._closePresetForm(true);
    this._showError(null);
    const saved = await this._putPreset(preset, `Couldn't save preset "${name}"`);
    if (saved) this._showNotice(`Saved preset "${name}".`);
  }

  /** Save a preset in place of any with the same name. */
  _putPreset(preset, errorText) {
    const list = this._presets.filter((p) => !samePresetName(p.name, preset.name));
    list.push(preset);
    list.sort((a, b) => a.name.localeCompare(b.name));
    return this._changePresets(list, { type: PRESETS_WS_PREFIX + "save", preset }, errorText);
  }

  async _deletePreset(name) {
    const root = this.shadowRoot;
    const index = this._presets.findIndex((p) => p.name === name);
    if (index === -1) return;
    const removed = this._presets[index];
    const hadFocus = root.activeElement?.closest?.(".preset-list");
    this._showError(null);
    const deleted = this._changePresets(
      this._presets.filter((p) => p !== removed),
      { type: PRESETS_WS_PREFIX + "delete", name },
      `Couldn't delete preset "${name}"`
    );
    const undo = () => this._putPreset(removed, `Couldn't restore preset "${removed.name}"`);
    this._showNotice(`Deleted preset "${removed.name}".`, undo);
    // Keep keyboard focus nearby: the next preset, else the Undo button.
    if (hadFocus) {
      const buttons = root.querySelectorAll(".preset-list button.apply");
      (buttons[Math.min(index, buttons.length - 1)] || root.querySelector(".notice .undo")).focus();
    }
    // It wasn't deleted after all: take back the notice and its Undo.
    if (!(await deleted) && this._noticeUndo === undo) this._showNotice(null);
  }

  /**
   * Select a preset's lights (in place of this card's current selection) and
   * put each one back as it was saved. Lights that no longer exist, aren't on
   * this card, or are unavailable are skipped.
   */
  async _applyPreset(name) {
    const preset = this._presets.find((p) => p.name === name);
    if (!preset) return;
    const states = this._hass.states;
    const ids = Object.keys(preset.lights).filter((id) => this._entityIds.includes(id));
    const skipped = Object.keys(preset.lights).length - ids.length;

    for (const id of this._entityIds) this._selected.delete(id);
    for (const id of ids) this._selected.add(id);
    this._saveSelection();
    this._render();

    const usable = ids.filter(
      (id) => preset.lights[id].state && states[id] && states[id].state !== "unavailable"
    );
    const failures = [];
    const attempt = (promise, what) =>
      promise.catch((err) => failures.push(`${what} (${err?.message || err})`));

    // 1. Stop candle effects the preset doesn't have; this also restores brightness.
    const stop = usable.filter((id) => this._candles.has(id) && !preset.lights[id].candle);
    if (stop.length) {
      await attempt(
        this._hass.callWS({ type: CANDLE_WS_PREFIX + "set", entity_id: stop, enabled: false }),
        "stopping candle effects"
      );
    }

    // 2. On/off, brightness and color.
    await Promise.all(
      usable.map((id) => {
        const light = preset.lights[id];
        const target = { entity_id: id };
        if (light.state === "off") {
          return attempt(this._hass.callService("light", "turn_off", {}, target), this._name(id));
        }
        const data = {};
        if (light.brightness != null) data.brightness = light.brightness;
        if (light.color_temp_kelvin != null) data.color_temp_kelvin = light.color_temp_kelvin;
        else if (light.rgb_color) data.rgb_color = light.rgb_color;
        return attempt(this._hass.callService("light", "turn_on", data, target), this._name(id));
      })
    );

    // 3. Candle effects, one request per set of identical settings.
    const groups = new Map();
    for (const id of usable) {
      const candle = preset.lights[id].candle;
      if (!candle) continue;
      const key = JSON.stringify([candle.low, candle.high, candle.interval, candle.gust]);
      if (!groups.has(key)) groups.set(key, { candle, ids: [] });
      groups.get(key).ids.push(id);
    }
    await Promise.all(
      [...groups.values()].map(({ candle, ids: group }) => {
        const msg = { type: CANDLE_WS_PREFIX + "set", entity_id: group, enabled: true };
        if (candle.low != null && candle.high != null) Object.assign(msg, { low: candle.low, high: candle.high });
        // Presets saved before 0.0.17 may hold 0.8 s, below today's minimum.
        if (candle.interval != null) msg.interval = Math.max(MIN_INTERVAL, candle.interval);
        if (candle.gust != null) msg.gust = candle.gust;
        return attempt(this._hass.callWS(msg), "starting candle effects");
      })
    );

    const unavailable = ids.length - usable.length;
    const notes = [];
    if (skipped) notes.push(`${skipped} ${skipped === 1 ? "light isn't" : "lights aren't"} on this card`);
    if (unavailable) notes.push(`${unavailable} ${unavailable === 1 ? "light was" : "lights were"} unavailable`);
    this._showNotice(
      `Applied preset "${preset.name}"` + (notes.length ? `; ${notes.join(", ")}.` : ".")
    );
    this._showError(
      failures.length ? `Some of the preset couldn't be applied: ${failures.join("; ")}` : null
    );
  }

  _renderPresets() {
    const root = this.shadowRoot;
    root.querySelector(".presets").hidden = !this._presets.length && !this._entityIds.length;
    const signature = JSON.stringify(this._presets.map((p) => [p.name, Object.keys(p.lights)]));
    if (signature === this._presetsSignature) return;
    this._presetsSignature = signature;
    root.querySelector(".preset-list").replaceChildren(
      ...this._presets.map((preset) => buildPresetChip(preset))
    );
    if (!root.querySelector(".preset-form").hidden) this._updatePresetHint();
  }

  /** A short message, optionally with an Undo button; it clears after a while. */
  _showNotice(text, undo = null) {
    const root = this.shadowRoot;
    clearTimeout(this._noticeTimer);
    this._noticeUndo = undo;
    root.querySelector(".notice-text").textContent = text || "";
    root.querySelector(".notice").hidden = !text;
    root.querySelector(".notice .undo").hidden = !undo;
    if (text) this._noticeTimer = setTimeout(() => this._showNotice(null), undo ? 10000 : 5000);
  }

  _showError(text) {
    const el = this.shadowRoot.querySelector(".error");
    el.textContent = text || "";
    el.hidden = !text;
  }
}

function buildLightRow(id) {
  const li = document.createElement("li");
  li.className = "light";
  li.dataset.entityId = id;
  const tileIcon = document.createElement("span");
  tileIcon.className = "tile-icon";
  const icon = document.createElement("ha-icon");
  icon.className = "light-icon";
  const info = document.createElement("span");
  info.className = "tile-info";
  const name = document.createElement("span");
  name.className = "name";
  const state = document.createElement("span");
  state.className = "state";
  const candle = document.createElement("ha-icon");
  candle.className = "candle-icon";
  candle.setAttribute("icon", "mdi:candle");
  candle.title = "Candle effect on";
  candle.hidden = true;
  tileIcon.append(icon, candle);
  info.append(name, state);
  li.append(tileIcon, info, buildRemoveButton({ entityId: id }));
  return li;
}

function buildAreaRow(group) {
  const li = document.createElement("li");
  li.className = "area";
  li.dataset.area = group.key;
  const name = document.createElement("span");
  name.className = "name";
  const count = document.createElement("span");
  count.className = "area-count";
  li.append(name, count, buildRemoveButton({ area: group.key }));
  return li;
}

function buildAreaTile(area) {
  const button = document.createElement("button");
  button.className = "area-tile";
  button.dataset.area = area.key;
  const icon = document.createElement("ha-icon");
  icon.setAttribute("icon", area.icon);
  const info = document.createElement("span");
  info.className = "area-info";
  const name = document.createElement("span");
  name.className = "area-name";
  const text = document.createElement("span");
  text.textContent = area.name;
  name.append(text);
  const selected = document.createElement("span");
  selected.className = "area-selected";
  info.append(name, selected);
  button.append(icon, info);
  return button;
}

function buildRemoveButton(data) {
  const button = document.createElement("button");
  button.className = "remove";
  button.title = "Remove";
  Object.assign(button.dataset, data);
  const icon = document.createElement("ha-icon");
  icon.setAttribute("icon", "mdi:close");
  button.append(icon);
  return button;
}

function buildPresetChip(preset) {
  const li = document.createElement("li");
  li.className = "preset";
  const apply = document.createElement("button");
  apply.className = "apply";
  apply.dataset.preset = preset.name;
  apply.textContent = preset.name;
  const count = Object.keys(preset.lights).length;
  apply.title = `Apply preset: ${count} ${count === 1 ? "light" : "lights"}`;
  const remove = buildRemoveButton({ preset: preset.name });
  remove.title = "Delete preset";
  remove.setAttribute("aria-label", `Delete preset ${preset.name}`);
  li.append(apply, remove);
  return li;
}

function buildOptionRow(option, index) {
  const li = document.createElement("li");
  li.className = "option";
  li.id = `option-${index}`;
  li.dataset.index = String(index);
  li.setAttribute("role", "option");
  const label = document.createElement("span");
  label.className = "label";
  const name = document.createElement("span");
  name.className = "name";
  name.textContent = option.name;
  const detail = document.createElement("span");
  detail.className = "sub";
  detail.textContent = option.detail;
  label.append(name, detail);
  const kind = document.createElement("span");
  kind.className = "kind";
  kind.textContent = option.kind;
  li.append(label, kind);
  return li;
}

function buildTextRow(className, text) {
  const li = document.createElement("li");
  li.className = className;
  li.textContent = text;
  return li;
}

function describeState(stateObj) {
  if (!stateObj) return "Missing";
  const b = stateObj.attributes.brightness;
  if (stateObj.state === "on" && b != null) return `${Math.round((b / 255) * 100)}%`;
  return stateObj.state.charAt(0).toUpperCase() + stateObj.state.slice(1);
}

/** A light's color for its tile, with pale ones made to stand out as Home Assistant's tile card does. */
function tileColor(rgb) {
  const max = Math.max(...rgb);
  const saturation = max ? 1 - Math.min(...rgb) / max : 0;
  if (saturation >= 0.4) return rgb;
  if (saturation < 0.1) return rgb.map((v) => Math.round((v / (max || 1)) * 225));
  // Raise the saturation to 0.4, keeping hue and brightness.
  return rgb.map((v) => Math.round(max - ((max - v) * 0.4) / saturation));
}

function rgbToCss(rgb) {
  return `rgb(${rgb.join(", ")})`;
}

/** Lights report back a slightly different color than they were sent. */
function rgbClose(a, b) {
  return Boolean(a && b) && a.every((v, i) => Math.abs(v - b[i]) <= 16);
}

// Colors are compared by the RGB color Home Assistant reports for every color
// mode, so a white set on an RGB light and a color-temperature light matches.
function sameColor(a, b) {
  return rgbClose(a.rgb_color, b.rgb_color);
}

function presetMatches(preset, attrs) {
  return rgbClose(attrs.rgb_color, presetRgb(preset));
}

function presetRgb(preset) {
  return preset.rgb || kelvinToRgb(preset.kelvin);
}

/** RGB of a color temperature, as Home Assistant's color_temperature_to_rgb. */
function kelvinToRgb(kelvin) {
  const t = kelvin / 100;
  const clamp = (v) => Math.round(Math.max(0, Math.min(255, v)));
  const r = t <= 66 ? 255 : 329.698727446 * (t - 60) ** -0.1332047592;
  const g =
    t <= 66
      ? 99.4708025861 * Math.log(t) - 161.1195681661
      : 288.1221695283 * (t - 60) ** -0.0755148492;
  const b = t >= 66 ? 255 : t <= 19 ? 0 : 138.5177312231 * Math.log(t - 10) - 305.0447927307;
  return [clamp(r), clamp(g), clamp(b)];
}

function rgbToHex(rgb) {
  return `#${rgb.map((v) => Math.round(v).toString(16).padStart(2, "0")).join("")}`;
}

function hexToRgb(hex) {
  const n = parseInt(hex.slice(1), 16);
  return [(n >> 16) & 255, (n >> 8) & 255, n & 255];
}

if (!customElements.get(CARD_TAG)) {
  customElements.define(CARD_TAG, OrbControlCard);
  window.customCards = window.customCards || [];
  window.customCards.push({
    type: CARD_TAG,
    name: "Orb Control",
    description: "Select a set of lights and change them together.",
  });
}

// ---- sidebar panel ---------------------------------------------------------

const PANEL_STYLE = `
  :host { display: block; min-height: 100%; background: var(--primary-background-color); }
  .toolbar { position: sticky; top: 0; z-index: 4; display: flex; align-items: center; box-sizing: border-box;
             height: calc(var(--header-height, 56px) + var(--safe-area-inset-top, 0px));
             padding: var(--safe-area-inset-top, 0px) 12px 0;
             background: var(--app-header-background-color, var(--primary-color));
             color: var(--app-header-text-color, #fff);
             border-bottom: var(--app-header-border-bottom, none); }
  .toolbar .title { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
                    padding-inline-start: 24px; font-size: var(--ha-font-size-xl, 20px);
                    font-weight: var(--ha-font-weight-normal, 400); }
  :host([narrow]) .toolbar .title { padding-inline-start: 8px; }
  /* isolation: keeps the card's search results below the toolbar. */
  .content { isolation: isolate; max-width: 640px; margin: 0 auto; box-sizing: border-box;
             padding: 16px 16px calc(16px + var(--safe-area-inset-bottom, 0px)); }
`;

/**
 * Full-page view shown from the sidebar. Home Assistant sets the `hass`,
 * `narrow`, `route` and `panel` properties; `panel.config` comes from
 * panel_custom.async_register_panel in __init__.py.
 */
class OrbControlPanel extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this.shadowRoot.innerHTML = `
      <style>${PANEL_STYLE}</style>
      <div class="toolbar">
        <ha-menu-button></ha-menu-button>
        <span class="title"></span>
      </div>
      <div class="content"></div>
    `;
    this._menuButton = this.shadowRoot.querySelector("ha-menu-button");
    this._card = document.createElement(CARD_TAG);
    this._card.toggleAttribute("page", true);
    this.shadowRoot.querySelector(".content").append(this._card);
  }

  set hass(hass) {
    this._hass = hass;
    this._menuButton.hass = hass;
    this._update();
  }

  set narrow(narrow) {
    // In narrow mode the sidebar is hidden; the menu button opens it.
    this._menuButton.narrow = narrow;
    this.toggleAttribute("narrow", Boolean(narrow));
  }

  set panel(panel) {
    this._panel = panel;
    this._update();
  }

  set route(_route) {}

  _update() {
    if (!this._panel || !this._hass) return;
    this.shadowRoot.querySelector(".title").textContent =
      this._panel.title || "Orb Control";
    const selection = this._panel.config?.selection || "default";
    if (selection !== this._selection) {
      this._selection = selection;
      this._card.setConfig({ title: "Lights", selection });
    }
    this._card.hass = this._hass;
  }
}

if (!customElements.get(PANEL_TAG)) {
  customElements.define(PANEL_TAG, OrbControlPanel);
}
