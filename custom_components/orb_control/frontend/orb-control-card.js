/**
 * Orb Control frontend: the dashboard card and the sidebar panel.
 *
 * Both live in this one module so the browser loads a single file and the
 * card and panel are always the same version.
 *
 * Card: a Lovelace card for picking a set of lights and applying changes
 * (on/off/toggle, brightness, color) to all of them at once. Each light also
 * has a candle button that makes its brightness flicker like a flame, with
 * sliders for the lowest and highest brightness while it's on. The effect
 * runs in Home Assistant, so it continues with the page closed.
 *
 * Card config:
 *   type: custom:orb-control-card
 *   title: Orb Control            # optional
 *   entities:                     # optional; defaults to every light
 *     - light.kitchen
 *     - light.hallway
 *   selection: living_room        # optional; name of the shared selection
 *                                 # (default: "default")
 *
 * The selection is stored by the integration (not the browser), so it is the
 * same on every device and Python code can read it.
 */

// Must match "version" in manifest.json (tests/test_frontend.py checks this).
const CARD_VERSION = "0.0.5";

const CARD_TAG = "orb-control-card";
const PANEL_TAG = "orb-control-panel";
const WS_PREFIX = "orb_control/selection/";
const CANDLE_WS_PREFIX = "orb_control/candle/";

const STYLE = `
  ha-card { padding: 16px; }
  .header { display: flex; align-items: baseline; justify-content: space-between; gap: 8px; }
  .title { font-size: 1.25em; font-weight: 500; }
  .count { color: var(--secondary-text-color); font-size: 0.9em; }
  .bulk { display: flex; gap: 8px; margin: 12px 0 8px; }
  ul { list-style: none; margin: 0; padding: 0; max-height: 320px; overflow-y: auto; }
  li { display: flex; flex-wrap: wrap; align-items: center; gap: 4px; }
  li label { flex: 1; min-width: 0; display: flex; align-items: center; gap: 10px; padding: 6px 4px; cursor: pointer; border-radius: 6px; }
  li label:hover { background: var(--secondary-background-color); }
  li .name { flex: 1; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  li .state { color: var(--secondary-text-color); font-size: 0.85em; }
  li.on .state { color: var(--state-light-active-color, var(--primary-color)); }
  li.unavailable .name { color: var(--disabled-text-color); }
  button.candle { padding: 4px 6px; border: none; background: none; color: var(--secondary-text-color);
                  --mdc-icon-size: 20px; }
  button.candle.active { color: var(--state-light-active-color, #ff9800); }
  button.candle.active ha-icon { animation: flicker 1.6s infinite; }
  .candle-range { flex-basis: 100%; display: flex; flex-wrap: wrap; gap: 4px 16px;
                  padding: 0 4px 8px 32px; font-size: 0.85em; color: var(--secondary-text-color); }
  .candle-range label { flex: 1; min-width: 150px; display: flex; align-items: center; gap: 6px; }
  .candle-range input { flex: 1; min-width: 0; }
  .candle-range .value { width: 2.6em; text-align: right; }
  @keyframes flicker { 0%, 100% { opacity: 1; } 30% { opacity: 0.6; } 45% { opacity: 0.9; } 70% { opacity: 0.5; } }
  .controls { border-top: 1px solid var(--divider-color); margin-top: 12px; padding-top: 12px;
              display: flex; flex-direction: column; gap: 12px; }
  .buttons { display: flex; gap: 8px; }
  .row { display: flex; align-items: center; gap: 10px; }
  .row span:first-child { width: 80px; }
  .row input[type=range] { flex: 1; }
  .brightness-value { width: 3em; text-align: right; }
  button { font: inherit; padding: 6px 12px; border-radius: 6px; cursor: pointer;
           border: 1px solid var(--divider-color); background: var(--card-background-color);
           color: var(--primary-text-color); }
  .buttons button { flex: 1; background: var(--primary-color); color: var(--text-primary-color, #fff); border: none; }
  button:disabled, input:disabled { opacity: 0.5; cursor: default; }
  .empty, .error { color: var(--secondary-text-color); padding: 8px 0; }
  .error { color: var(--error-color); }
  .version { margin-top: 8px; font-size: 0.75em; text-align: right; color: var(--secondary-text-color); }
  .version.mismatch { text-align: left; color: var(--warning-color, #ff9800); }
  [hidden] { display: none !important; }
`;

class OrbControlCard extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._selected = new Set();
    this._candles = new Set();
    this._candleRanges = {};
    this._entityIds = [];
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
      this._unsubscribe("_selectionSub");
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
    this._unsubscribe("_selectionSub");
    this._unsubscribe("_candleSub");
  }

  getCardSize() {
    return 4 + Math.min(this._entityIds.length, 8);
  }

  // ---- rendering -------------------------------------------------------

  _render() {
    if (!this._config || !this._hass) return;
    if (!this._built) this._build();
    this._subscribe();

    const ids = this._candidateIds();
    if (ids.join() !== this._entityIds.join()) {
      this._entityIds = ids;
      this._renderList();
    }
    this._updateList();
    this._updateControls();
  }

  _build() {
    const root = this.shadowRoot;
    root.innerHTML = `
      <style>${STYLE}</style>
      <ha-card>
        <div class="header"><span class="title"></span><span class="count"></span></div>
        <div class="bulk">
          <button data-select="all">Select all</button>
          <button data-select="none">Clear</button>
        </div>
        <ul class="lights"></ul>
        <div class="empty" hidden>No lights found.</div>
        <div class="controls">
          <div class="buttons">
            <button data-service="turn_on">On</button>
            <button data-service="turn_off">Off</button>
            <button data-service="toggle">Toggle</button>
          </div>
          <label class="row">
            <span>Brightness</span>
            <input class="brightness" type="range" min="1" max="100" value="100">
            <span class="brightness-value">100%</span>
          </label>
          <label class="row">
            <span>Color</span>
            <input class="color" type="color" value="#ffffff">
          </label>
        </div>
        <div class="error" hidden></div>
        <div class="version"></div>
      </ha-card>
    `;
    root.querySelector(".title").textContent = this._config.title;

    root.querySelector(".bulk").addEventListener("click", (ev) => {
      const which = ev.target.closest("button")?.dataset.select;
      if (!which) return;
      // Only touch the lights this card shows; others in the selection stay.
      for (const id of this._entityIds) {
        if (which === "all") this._selected.add(id);
        else this._selected.delete(id);
      }
      this._saveSelection();
      this._updateList();
    });

    root.querySelector(".lights").addEventListener("input", (ev) => {
      if (ev.target.closest(".candle-range")) this._onRangeInput(ev.target);
    });

    root.querySelector(".lights").addEventListener("change", (ev) => {
      const range = ev.target.closest(".candle-range");
      if (range) {
        this._setCandleRange(
          range.dataset.entityId,
          Number(range.querySelector("input.low").value),
          Number(range.querySelector("input.high").value)
        );
        return;
      }
      if (ev.target.type !== "checkbox") return;
      const id = ev.target.dataset.entityId;
      if (!id) return;
      if (ev.target.checked) this._selected.add(id);
      else this._selected.delete(id);
      this._saveSelection();
    });

    root.querySelector(".lights").addEventListener("click", (ev) => {
      const button = ev.target.closest("button.candle");
      if (button) this._setCandle(button.dataset.entityId, !this._candles.has(button.dataset.entityId));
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

    root.querySelector(".color").addEventListener("change", (ev) => {
      this._callLights("turn_on", { rgb_color: hexToRgb(ev.target.value) });
    });

    this._showVersion();
    this._built = true;
  }

  _renderList() {
    const list = this.shadowRoot.querySelector(".lights");
    list.replaceChildren(
      ...this._entityIds.map((id) => {
        const li = document.createElement("li");
        li.dataset.entityId = id;
        const label = document.createElement("label");
        const box = document.createElement("input");
        box.type = "checkbox";
        box.dataset.entityId = id;
        const name = document.createElement("span");
        name.className = "name";
        const state = document.createElement("span");
        state.className = "state";
        label.append(box, name, state);
        const candle = document.createElement("button");
        candle.className = "candle";
        candle.dataset.entityId = id;
        const icon = document.createElement("ha-icon");
        icon.setAttribute("icon", "mdi:candle");
        candle.append(icon);
        li.append(label, candle, buildRangeControls(id));
        return li;
      })
    );
    this.shadowRoot.querySelector(".empty").hidden = this._entityIds.length > 0;
  }

  _updateList() {
    for (const li of this.shadowRoot.querySelectorAll(".lights li")) {
      const id = li.dataset.entityId;
      const stateObj = this._hass.states[id];
      li.querySelector("input").checked = this._selected.has(id);
      li.querySelector(".name").textContent = this._name(id);
      li.querySelector(".state").textContent = describeState(stateObj);
      li.classList.toggle("on", stateObj?.state === "on");
      li.classList.toggle("unavailable", !stateObj || stateObj.state === "unavailable");

      const candle = li.querySelector("button.candle");
      const active = this._candles.has(id);
      const dimmable = supportsBrightness(stateObj);
      candle.classList.toggle("active", active);
      candle.setAttribute("aria-pressed", String(active));
      // Always allow switching an active effect off.
      candle.disabled = !active && !dimmable;
      candle.title = active
        ? "Candle effect on (click to stop)"
        : dimmable
          ? "Candle effect"
          : "Candle effect needs a dimmable light";

      const range = li.querySelector(".candle-range");
      range.hidden = !active;
      const saved = this._candleRanges[id];
      if (saved) {
        for (const end of ["low", "high"]) {
          const input = range.querySelector(`input.${end}`);
          // Don't move a slider out from under the user's finger.
          if (this.shadowRoot.activeElement !== input) input.value = saved[end];
          range.querySelector(`.${end}-value`).textContent = `${input.value}%`;
        }
      }
    }
  }

  _updateControls() {
    const count = this._targets().length;
    const root = this.shadowRoot;
    root.querySelector(".count").textContent =
      `${count} of ${this._entityIds.length} selected`;
    for (const el of root.querySelectorAll(".controls button, .controls input")) {
      el.disabled = count === 0;
    }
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

  // ---- shared selection (stored by the integration) -----------------------

  _subscribe() {
    if (!this._hass || !this.isConnected) return;
    this._checkVersion();
    this._subscribeTo(
      "_selectionSub",
      { type: WS_PREFIX + "subscribe", key: this._key },
      (msg) => (this._selected = new Set(msg.entity_ids)),
      "Couldn't load the selection"
    );
    this._subscribeTo(
      "_candleSub",
      { type: CANDLE_WS_PREFIX + "subscribe" },
      (msg) => {
        this._candles = new Set(msg.entity_ids);
        this._candleRanges = msg.ranges || {};
      },
      "Couldn't load candle effects"
    );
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
    const promise = this._hass.connection.subscribeMessage((msg) => {
      onMessage(msg);
      this._updateList();
      this._updateControls();
    }, message);
    this[field] = promise;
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
    const range = input.closest(".candle-range");
    const low = range.querySelector("input.low");
    const high = range.querySelector("input.high");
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
    range.querySelector(".low-value").textContent = `${low.value}%`;
    range.querySelector(".high-value").textContent = `${high.value}%`;
  }

  async _setCandleRange(entityId, low, high) {
    this._showError(null);
    try {
      await this._hass.callWS({
        type: CANDLE_WS_PREFIX + "range",
        entity_id: entityId,
        low,
        high,
      });
    } catch (err) {
      this._showError(`Failed to change the candle range: ${err?.message || err}`);
    }
  }

  async _setCandle(entityId, enabled) {
    this._showError(null);
    try {
      await this._hass.callWS({
        type: CANDLE_WS_PREFIX + "set",
        entity_id: entityId,
        enabled,
      });
    } catch (err) {
      this._showError(`Failed to change the candle effect: ${err?.message || err}`);
    }
  }

  async _saveSelection() {
    this._updateControls();
    this._showError(null);
    try {
      await this._hass.callWS({
        type: WS_PREFIX + "set",
        key: this._key,
        entity_ids: [...this._selected],
      });
    } catch (err) {
      this._showError(`Failed to save the selection: ${err?.message || err}`);
    }
  }

  _showError(text) {
    const el = this.shadowRoot.querySelector(".error");
    el.textContent = text || "";
    el.hidden = !text;
  }
}

function describeState(stateObj) {
  if (!stateObj) return "missing";
  if (stateObj.state !== "on") return stateObj.state;
  const b = stateObj.attributes.brightness;
  return b == null ? "on" : `${Math.round((b / 255) * 100)}%`;
}

/** Low/high sliders shown under a light while its candle effect is on. */
function buildRangeControls(entityId) {
  const range = document.createElement("div");
  range.className = "candle-range";
  range.dataset.entityId = entityId;
  range.hidden = true;
  for (const [end, text, value] of [["low", "Low", 30], ["high", "High", 70]]) {
    const label = document.createElement("label");
    const name = document.createElement("span");
    name.textContent = text;
    const input = document.createElement("input");
    input.type = "range";
    input.min = "1";
    input.max = "100";
    input.value = String(value);
    input.className = end;
    input.setAttribute("aria-label", `Candle ${end} brightness`);
    const shown = document.createElement("span");
    shown.className = `value ${end}-value`;
    shown.textContent = `${value}%`;
    label.append(name, input, shown);
    range.append(label);
  }
  return range;
}

function supportsBrightness(stateObj) {
  const modes = stateObj?.attributes.supported_color_modes || [];
  return modes.some((mode) => mode !== "onoff" && mode !== "unknown");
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
  :host { display: block; height: 100%; background: var(--primary-background-color); }
  .toolbar { display: flex; align-items: center; gap: 4px; height: var(--header-height, 56px);
             padding: 0 12px; box-sizing: border-box; font-size: 20px;
             background: var(--app-header-background-color, var(--primary-color));
             color: var(--app-header-text-color, var(--text-primary-color, #fff));
             border-bottom: var(--app-header-border-bottom, none); }
  .toolbar .title { margin-left: 12px; }
  .content { max-width: 640px; margin: 0 auto; padding: 16px; box-sizing: border-box; }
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
