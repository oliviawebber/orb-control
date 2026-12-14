/**
 * Orb Control frontend: the dashboard card and the sidebar panel.
 *
 * Both live in this one module so the browser loads a single file and the
 * card and panel are always the same version.
 *
 * Card: a Lovelace card for picking a set of lights and applying changes
 * (on/off/toggle, brightness, color, candle effect) to all of them at once.
 * The list shows only the selected lights, plus search results while the
 * search box has text: search by light name, entity ID or area name, then
 * tick lights or whole areas to add them. Both lists are grouped by area.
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
 *   selection: living_room        # optional; name of the shared selection
 *                                 # (default: "default")
 *
 * The selection is stored by the integration (not the browser), so it is the
 * same on every device and Python code can read it.
 */

// Must match "version" in manifest.json (tests/test_frontend.py checks this).
const CARD_VERSION = "0.0.9";

const CARD_TAG = "orb-control-card";
const PANEL_TAG = "orb-control-panel";
const WS_PREFIX = "orb_control/selection/";
const CANDLE_WS_PREFIX = "orb_control/candle/";

const STYLE = `
  ha-card { padding: 16px; }
  .header { display: flex; align-items: baseline; justify-content: space-between; gap: 8px; }
  .title { font-size: 1.25em; font-weight: 500; }
  .count { color: var(--secondary-text-color); font-size: 0.9em; }
  .search { display: block; width: 100%; box-sizing: border-box; margin-top: 12px; padding: 8px 10px;
            font: inherit; border-radius: 6px; border: 1px solid var(--divider-color);
            background: var(--card-background-color); color: var(--primary-text-color); }
  .search:focus { outline: 2px solid var(--primary-color); outline-offset: -1px; }
  .bulk { display: flex; gap: 8px; margin: 8px 0; }
  ul { list-style: none; margin: 0; padding: 0; max-height: 320px; overflow-y: auto; }
  li { display: flex; flex-wrap: wrap; align-items: center; gap: 4px; }
  li label { flex: 1; min-width: 0; display: flex; align-items: center; gap: 10px; padding: 6px 4px; cursor: pointer; border-radius: 6px; }
  li label:hover { background: var(--secondary-background-color); }
  li .name { flex: 1; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  li .state { color: var(--secondary-text-color); font-size: 0.85em; }
  li.on .state { color: var(--state-light-active-color, var(--primary-color)); }
  li.unavailable .name { color: var(--disabled-text-color); }
  li.area label { margin-top: 6px; font-weight: 500; font-size: 0.9em; color: var(--secondary-text-color); }
  li.area .area-count { font-weight: normal; font-size: 0.9em; }
  ul.grouped li.light label { padding-left: 24px; }
  li.section { padding: 10px 4px 2px; font-size: 0.75em; font-weight: 500; letter-spacing: 0.05em;
               text-transform: uppercase; color: var(--secondary-text-color); }
  li.section:first-child { padding-top: 4px; }
  li.note { padding: 6px 4px; font-size: 0.9em; color: var(--secondary-text-color); }
  li .candle-icon { --mdc-icon-size: 16px; color: var(--state-light-active-color, #ff9800);
                    animation: flicker 1.6s infinite; }
  @keyframes flicker { 0%, 100% { opacity: 1; } 30% { opacity: 0.6; } 45% { opacity: 0.9; } 70% { opacity: 0.5; } }
  .controls { border-top: 1px solid var(--divider-color); margin-top: 12px; padding-top: 12px;
              display: flex; flex-direction: column; gap: 12px; }
  .buttons { display: flex; gap: 8px; }
  .row { display: flex; align-items: center; gap: 10px; }
  .row > span:first-child { width: 90px; flex-shrink: 0; }
  .row input[type=range] { flex: 1; }
  .row .value { width: 3.5em; text-align: right; }
  .candle-toggle { display: inline-flex; align-items: center; gap: 6px; --mdc-icon-size: 18px; }
  .candle-toggle.on { background: var(--state-light-active-color, #ff9800); border-color: transparent;
                      color: var(--text-primary-color, #fff); }
  .candle-toggle.on ha-icon, .candle-toggle.mixed ha-icon { animation: flicker 1.6s infinite; }
  .candle-toggle.mixed { border-color: var(--state-light-active-color, #ff9800); }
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
    this._candleFlicker = {};
    this._entityIds = [];
    this._sections = [];
    this._filter = "";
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

    this._entityIds = this._candidateIds();
    this._sections = this._buildSections();
    // Rebuild rows only when what's listed changes (lights, areas, search,
    // selection); otherwise just refresh states in place.
    const signature = JSON.stringify([
      this._entityIds.some((id) => this._areaId(id)),
      this._sections.map((s) => [
        s.id,
        s.note,
        s.groups.map((g) => [g.key, g.name, g.ids]),
      ]),
    ]);
    if (signature !== this._listSignature) {
      this._listSignature = signature;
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
        <input class="search" type="search" placeholder="Search lights or areas"
               aria-label="Search lights or areas" autocomplete="off">
        <div class="bulk">
          <button data-select="all" hidden>Select matches</button>
          <button data-select="none">Clear selection</button>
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
            <span class="value brightness-value">100%</span>
          </label>
          <label class="row">
            <span>Color</span>
            <input class="color" type="color" value="#ffffff">
          </label>
          <div class="row">
            <span>Candle</span>
            <button class="candle-toggle" aria-pressed="false">
              <ha-icon icon="mdi:candle"></ha-icon><span class="candle-status">Off</span>
            </button>
          </div>
          <label class="row">
            <span>Candle low</span>
            <input class="candle-low" type="range" min="1" max="100" value="30">
            <span class="value candle-low-value">30%</span>
          </label>
          <label class="row">
            <span>Candle high</span>
            <input class="candle-high" type="range" min="1" max="100" value="70">
            <span class="value candle-high-value">70%</span>
          </label>
          <label class="row" title="Average seconds between candle brightness changes">
            <span>Interval</span>
            <input class="candle-interval" type="range" min="0.8" max="10" step="0.1" value="0.8">
            <span class="value candle-interval-value">0.8 s</span>
          </label>
          <label class="row" title="Chance at each change of a gust dimming the candle">
            <span>Gust chance</span>
            <input class="candle-gust" type="range" min="0" max="100" value="10">
            <span class="value candle-gust-value">10%</span>
          </label>
        </div>
        <div class="error" hidden></div>
        <div class="version"></div>
      </ha-card>
    `;
    root.querySelector(".title").textContent = this._config.title;
    this._listSignature = null;

    const search = root.querySelector(".search");
    search.value = this._filter;
    search.addEventListener("input", () => {
      this._filter = search.value;
      this._render();
    });

    root.querySelector(".bulk").addEventListener("click", (ev) => {
      const which = ev.target.closest("button")?.dataset.select;
      if (!which) return;
      // While searching, act on the matches; otherwise "Clear" empties this
      // card's part of the selection. Lights other cards show are kept.
      const ids = this._filter.trim()
        ? this._section("results").groups.flatMap((g) => g.ids)
        : this._entityIds;
      for (const id of ids) {
        if (which === "all") this._selected.add(id);
        else this._selected.delete(id);
      }
      this._saveSelection();
      this._render();
    });

    root.querySelector(".lights").addEventListener("change", (ev) => {
      if (ev.target.type !== "checkbox") return;
      const { entityId, area, section } = ev.target.dataset;
      // An area's checkbox selects or clears the lights listed under it.
      const ids =
        area !== undefined
          ? this._section(section).groups.find((g) => g.key === area)?.ids || []
          : entityId
            ? [entityId]
            : [];
      for (const id of ids) {
        if (ev.target.checked) this._selected.add(id);
        else this._selected.delete(id);
      }
      this._saveSelection();
      this._render();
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

    this._showVersion();
    this._built = true;
  }

  _renderList() {
    const root = this.shadowRoot;
    const list = root.querySelector(".lights");
    // Show area headings if any of the card's lights has an area (judged on
    // all lights, so headings don't come and go while typing a search).
    const grouped = this._entityIds.some((id) => this._areaId(id));
    list.classList.toggle("grouped", grouped);
    const rows = [];
    for (const section of this._sections) {
      rows.push(buildTextRow("section", section.title));
      if (section.note) rows.push(buildTextRow("note", section.note));
      for (const group of section.groups) {
        if (grouped) rows.push(buildAreaRow(group, section.id));
        for (const id of group.ids) rows.push(buildLightRow(id));
      }
    }
    list.replaceChildren(...rows);
    root.querySelector(".empty").hidden = this._entityIds.length > 0;
  }

  _updateList() {
    const root = this.shadowRoot;
    for (const li of root.querySelectorAll(".lights li.light")) {
      const id = li.dataset.entityId;
      const stateObj = this._hass.states[id];
      li.querySelector("input").checked = this._selected.has(id);
      li.querySelector(".name").textContent = this._name(id);
      li.querySelector(".state").textContent = describeState(stateObj);
      li.classList.toggle("on", stateObj?.state === "on");
      li.classList.toggle("unavailable", !stateObj || stateObj.state === "unavailable");
      li.querySelector(".candle-icon").hidden = !this._candles.has(id);
    }
    for (const li of root.querySelectorAll(".lights li.area")) {
      const group = this._section(li.dataset.section).groups.find(
        (g) => g.key === li.dataset.area
      );
      if (!group) continue;
      const total = group.ids.length;
      const chosen = group.ids.filter((id) => this._selected.has(id)).length;
      const box = li.querySelector("input");
      box.checked = chosen > 0 && chosen === total;
      box.indeterminate = chosen > 0 && chosen < total;
      li.querySelector(".name").textContent = group.name;
      li.querySelector(".area-count").textContent =
        li.dataset.section === "results"
          ? `${chosen} of ${total} selected`
          : `${total} ${total === 1 ? "light" : "lights"}`;
    }

    // "Select all" would add lights the list doesn't show, so it's only
    // offered for search matches.
    const filtering = Boolean(this._filter.trim());
    const selectButton = root.querySelector('[data-select="all"]');
    selectButton.hidden = !filtering;
    selectButton.textContent = "Select matches";
    root.querySelector('[data-select="none"]').textContent = filtering
      ? "Clear matches"
      : "Clear selection";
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
   * What the list shows: search results while the search box has text, then
   * the selected lights. A light matches on its name or entity ID; an area
   * matches on its name, bringing all of its lights.
   */
  _buildSections() {
    if (!this._entityIds.length) return [];
    const typed = this._filter.trim();
    const query = typed.toLowerCase();
    const sections = [];
    if (query) {
      const groups = this._groupLights(this._entityIds)
        .map((g) =>
          g.key && g.name.toLowerCase().includes(query)
            ? g
            : {
                ...g,
                ids: g.ids.filter(
                  (id) =>
                    this._name(id).toLowerCase().includes(query) ||
                    id.toLowerCase().includes(query)
                ),
              }
        )
        .filter((g) => g.ids.length);
      sections.push({
        id: "results",
        title: "Search results",
        groups,
        note: groups.length ? "" : `No lights or areas match "${typed}".`,
      });
    }
    const selected = this._targets();
    sections.push({
      id: "selected",
      title: selected.length ? `Selected (${selected.length})` : "Selected",
      groups: this._groupLights(selected),
      note: selected.length
        ? ""
        : query
          ? "Nothing selected yet. Tick lights or areas above to add them."
          : "No lights selected. Search for lights or areas to add them.",
    });
    return sections;
  }

  _section(id) {
    return this._sections.find((s) => s.id === id) || { groups: [] };
  }

  /** Group lights by area: areas by name, "No area" last. */
  _groupLights(ids) {
    const groups = new Map();
    for (const id of ids) {
      const areaId = this._areaId(id) || "";
      if (!groups.has(areaId)) {
        groups.set(areaId, {
          key: areaId,
          name: areaId ? this._hass.areas?.[areaId]?.name || areaId : "No area",
          ids: [],
        });
      }
      groups.get(areaId).ids.push(id);
    }
    return [...groups.values()].sort(
      (a, b) => Number(!a.key) - Number(!b.key) || a.name.localeCompare(b.name)
    );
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
        this._candleFlicker = msg.flicker || {};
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

function buildLightRow(id) {
  const li = document.createElement("li");
  li.className = "light";
  li.dataset.entityId = id;
  const label = document.createElement("label");
  const box = document.createElement("input");
  box.type = "checkbox";
  box.dataset.entityId = id;
  const name = document.createElement("span");
  name.className = "name";
  const state = document.createElement("span");
  state.className = "state";
  const candle = document.createElement("ha-icon");
  candle.className = "candle-icon";
  candle.setAttribute("icon", "mdi:candle");
  candle.title = "Candle effect on";
  candle.hidden = true;
  label.append(box, name, state, candle);
  li.append(label);
  return li;
}

function buildAreaRow(group, section) {
  const li = document.createElement("li");
  li.className = "area";
  li.dataset.area = group.key;
  li.dataset.section = section;
  const label = document.createElement("label");
  const box = document.createElement("input");
  box.type = "checkbox";
  box.dataset.area = group.key;
  box.dataset.section = section;
  const name = document.createElement("span");
  name.className = "name";
  const count = document.createElement("span");
  count.className = "area-count";
  label.append(box, name, count);
  li.append(label);
  return li;
}

function buildTextRow(className, text) {
  const li = document.createElement("li");
  li.className = className;
  li.textContent = text;
  return li;
}

function describeState(stateObj) {
  if (!stateObj) return "missing";
  if (stateObj.state !== "on") return stateObj.state;
  const b = stateObj.attributes.brightness;
  return b == null ? "on" : `${Math.round((b / 255) * 100)}%`;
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
