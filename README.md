# Orb Control

[![hacs_badge](https://img.shields.io/badge/HACS-Custom-41BDF5.svg)](https://hacs.xyz/)
[![Validate](https://github.com/oliviawebber/orb-control/actions/workflows/validate.yml/badge.svg)](https://github.com/oliviawebber/orb-control/actions/workflows/validate.yml)

A custom [Home Assistant](https://www.home-assistant.io/) integration for Orb Control.

## Installation

### HACS (recommended)

1. In Home Assistant, open **HACS**.
2. Open the menu (⋮) in the top right and choose **Custom repositories**.
3. Add `https://github.com/oliviawebber/orb-control` with the category **Integration**.
4. Search for **Orb Control**, install it, and restart Home Assistant.

### Manual

1. Copy `custom_components/orb_control` into the `custom_components` folder of your Home Assistant configuration directory.
2. Restart Home Assistant.

## Configuration

1. Go to **Settings → Devices & services → Add integration**.
2. Search for **Orb Control** and follow the prompts.

## Sidebar

Once the integration is set up, **Orb Control** appears in the Home Assistant sidebar. It opens a full-page view where you can select lights and change them together. It uses the `default` selection, the same one as a card without a `selection` option, so in the same browser the two stay in sync. The page is visible to every user. To hide it for yourself, long-press the sidebar title to rearrange or hide items.

## Dashboard card

The integration ships an **Orb Control** card and loads it automatically. You don't need to add a dashboard resource. To add the card, edit a dashboard, choose **Add card**, and search for "Orb Control". You can also add it in YAML:

```yaml
type: custom:orb-control-card
title: Living room          # optional
entities:                   # optional; defaults to every light
  - light.sofa_lamp
  - light.ceiling
selection: living_room      # optional; name of the selection to use (default: "default")
```

The card lists the lights you've selected, grouped by Home Assistant area. The buttons above the search box, styled like the area tiles on Home Assistant's overview page, show every area that has lights, in the same order as the overview. Press one to select all of that area's lights in place of any others; press it again to remove them. If only some of an area's lights are selected, its button reads "1 of 3".

To add single lights, or lights without an area, type in the search box: a list pops up with the areas whose name matches and the lights whose name or entity ID matches. Click one, or pick it with the arrow keys and Enter, to add it; picking an area adds all of its lights that aren't selected yet. Lights already selected aren't offered. Press the **X** on a light to remove it, the **X** on an area heading to remove all of that area's lights, or **Clear all** to remove every light. A light without an area of its own uses its device's area, and lights with neither are listed under "No area".

Select the lights you want to control, then use **On**, **Off** or **Toggle**, a color or the brightness slider. Each change applies to every selected light. Pick a color from the swatches: two whites (warm and cool) and seven colors, or the rainbow swatch at the end to choose any color. When the selected lights share a color, its swatch is ringed; a color that isn't one of the swatches shows in the middle of the rainbow swatch.

Each browser keeps its own selection, so a phone and a wall tablet can each control different lights. The selection is saved in the browser's local storage: it survives reloads and restarts, but isn't shared with other devices or other browsers on the same device, and clearing the browser's site data clears it. Cards with the same `selection` name in one browser share it and stay in sync, across tabs too. A card that uses `entities` changes only the lights it shows; any other lights in the selection stay selected.

Presets and light settings are different. Presets are saved for each Home Assistant user (see [Presets](#presets)). The candle effect and its range, interval and gust chance are stored by the integration, so they're the same on every device and for every user.

The integration must be set up (**Settings → Devices & services**) for the card to load.

### Presets

A preset saves the selected lights and how each one is set right now: on or off, brightness, color, and the candle effect with its range, interval and gust chance. Press **Save as preset** at the top of the card, type a name and press **Save**. Saving with the name of an existing preset replaces it.

Saved presets appear next to the button. Press one to apply it, or use the [`orb_control.apply_preset`](#actions-for-scripts-and-automations) action in a script or automation. The card selects the preset's lights in place of the current selection, and Home Assistant puts each one back as it was saved, starting or stopping candle effects as needed. Lights that have since been removed, aren't on this card (see `entities`), or are unavailable are skipped, and the card says how many. Press the **X** on a preset to delete it; **Undo** brings it back.

Presets are saved by the integration for your Home Assistant user, so they're available on every device you log in on, and every card and the sidebar panel show them. Other users don't see your presets and have their own. A change on one device shows on the others straight away. If a user is removed from Home Assistant, their presets are deleted too. Logins shared by several people, such as a wall tablet's own user, share one set of presets.

Versions before 0.0.20 saved presets in each browser. The first time the card loads in a browser that has them, it moves them to your user and removes them from the browser. If you already have a preset with the same name (in any case), yours is kept and the browser's copy is dropped. The presets go to whoever is logged in on that browser at the time.

### Candle effect

The **Candle** button makes the selected lights' brightness rise and fall at random, like a candle flame. It sits with the other shared controls, next to Color and Brightness. Lights that are off are turned on. Press it again to stop the effect and put each light back to its starting brightness. Turning a light off elsewhere also stops its effect. Lights running the effect show a small flickering candle in the list. If only some of the selected lights are running it, the button reads "On for 2 of 3", and pressing it starts the rest.

The effect's settings appear below the button only while the effect is running on at least one of the selected lights. The **Brightness** slider is hidden then, because the effect sets the brightness. **Candle low** and **Candle high** set the dimmest and brightest the flame gets, as a percentage of full brightness. Starting the effect uses the sliders' values. Moving a slider applies the new range to every selected light straight away, whether or not its effect is running. When all the selected lights share a range, the sliders show it.

**Interval** sets the average time between brightness changes, from 1 (the default) to 10 seconds. Each change waits a random time between half and one and a half times this, and fades over the same time, so lower values give a livelier flame and higher values a slow, gentle one. **Gust chance** is the percent chance at each change that a draught dips the flame into the bottom quarter of its range (default 10%). Like the range, both apply to every selected light straight away, are used when the effect starts, and are remembered per light.

The effect runs in Home Assistant, not in the browser, so it keeps going after you close the page and resumes after a restart. It needs a dimmable light; on/off-only lights in the selection are skipped, and the card names them. With the default interval, each candle light gets a brightness change about once a second. On large Zigbee networks or cloud-controlled lights, running many candles at once, or using a short interval, may make lights respond slowly; raise the interval if they lag.

## Actions for scripts and automations

Candle effects can be started and stopped, and presets applied, from scripts, automations and **Developer tools → Actions**. Ordinary light changes (on, off, brightness, color) don't need anything from Orb Control: use Home Assistant's own `light.turn_on` and `light.turn_off`.

The candle actions take a target, like the light actions do: lights, devices, areas, floors or labels. Only lights are used.

**`orb_control.start_candle`** starts the candle effect on the targeted lights, turning them on if needed. On lights already running it, it changes the settings instead. Every setting is optional; a setting you leave out keeps the value saved for that light (or the default). Lights that can't run the effect (missing or not dimmable) are skipped and a warning is logged. If none of the targeted lights can run it, the action fails.

| Field      | Description                                                         |
|------------|---------------------------------------------------------------------|
| `low`      | Dimmest the flame gets, 1–100% of full brightness. Give it with `high`. |
| `high`     | Brightest the flame gets, 1–100%. Must be above `low`.              |
| `interval` | Average seconds between brightness changes, 1–10.                   |
| `gust`     | Percent chance at each change of a dip into the bottom quarter of the range, 0–100. |

```yaml
script:
  evening_candles:
    sequence:
      - action: orb_control.start_candle
        target:
          area_id: living_room
        data:
          low: 15
          high: 50
          interval: 2
        response_variable: candles   # optional
```

The response lists the lights that are running the effect and those that were skipped, with the reason: `{"started": ["light.sofa_lamp"], "skipped": {"light.plug": "not_supported"}}`.

**`orb_control.stop_candle`** stops the effect on the targeted lights. With `restore` (the default, `true`), lights that are still on go back to the brightness they had when it started. Set `restore: false` to leave them at their current brightness, for example before setting a new brightness yourself.

```yaml
- action: orb_control.stop_candle
  target:
    entity_id: light.sofa_lamp
  data:
    restore: false
```

**`orb_control.apply_preset`** applies one of your presets (see [Presets](#presets)), the same way pressing it in the card does, except that it doesn't change any card's selection. Presets belong to a Home Assistant user, so the action needs to know whose to use:

| Field    | Description |
|----------|-------------|
| `preset` | Name of the preset, as the card shows it. Case doesn't matter. |
| `person` | Optional. The person whose presets to use; they must be linked to a Home Assistant user (**Settings → People**). Leave it out to use the presets of the user who started the action, for example by pressing a dashboard button that runs a script. Automations aren't started by a user, so they must give a person. |

```yaml
automation:
  - alias: Movie time
    triggers:
      - trigger: state
        entity_id: media_player.tv
        to: playing
    actions:
      - action: orb_control.apply_preset
        data:
          person: person.olivia
          preset: Movie
```

From outside Home Assistant, the action's data is the same fields as JSON. To apply a preset through the [REST API](https://developers.home-assistant.io/docs/api/rest/), send them to `/api/services/orb_control/apply_preset` with a [long-lived access token](https://www.home-assistant.io/docs/authentication/#your-account-profile):

```json
{
  "person": "person.olivia",
  "preset": "Movie"
}
```

```sh
curl -X POST \
  -H "Authorization: Bearer YOUR_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"person": "person.olivia", "preset": "Movie"}' \
  "http://homeassistant.local:8123/api/services/orb_control/apply_preset?return_response"
```

With a token, the request runs as the token's user, so leave out `person` to use your own presets. Add `?return_response` to the URL, as above, to get the result described below; the reply holds it under `service_response`:

```json
{
  "changed_states": [],
  "service_response": {
    "applied": ["light.sofa_lamp"],
    "skipped": {"light.porch": "unavailable"},
    "failed": {}
  }
}
```

Anyone who can edit scripts or automations can apply your presets this way, but they can't see or change them in the card. Lights that have been removed or are unavailable are skipped. A light that can't be set doesn't stop the others; it is logged, and the action fails only if no light could be set. The response lists what happened to each light: `{"applied": ["light.sofa_lamp"], "skipped": {"light.porch": "unavailable"}, "failed": {}}`. A light is skipped as `not_found` (removed) or `unavailable` (unavailable now, or when the preset was saved).

The card and the sidebar panel show changes made by these actions straight away.

## Using candle effects in code

Other code in the integration can control candle effects:

```python
from .candle import DATA_CANDLES

candles = hass.data[DATA_CANDLES]
candles.async_start("light.sofa_lamp")                    # saved or default range
candles.async_start("light.sofa_lamp", low=20, high=60)   # brightness percent
candles.async_set_range("light.sofa_lamp", 10, 40)        # applies immediately
candles.get_range("light.sofa_lamp")                      # (10, 40), or None
candles.async_set_flicker("light.sofa_lamp", interval=2.0, gust=25)  # seconds, percent
candles.get_flicker("light.sofa_lamp")                    # (2.0, 25), or None
await candles.async_stop("light.sofa_lamp")
candles.is_active("light.sofa_lamp")
candles.active()              # every light with the effect on
```

The same is available over the websocket API through the `orb_control/candle/set`, `orb_control/candle/range`, `orb_control/candle/flicker` and `orb_control/candle/subscribe` commands.

The card manages presets with the `orb_control/presets/subscribe`, `orb_control/presets/save`, `orb_control/presets/delete`, `orb_control/presets/import` and `orb_control/presets/apply` websocket commands. Each acts only on the presets of the user who sends it.

## Development

The tests need Python 3.13 or newer. To run them:

```sh
python3 -m venv .venv
.venv/bin/pip install -r requirements_test.txt
.venv/bin/pytest
```

To work on the card without Home Assistant, serve the repository and open the preview page:

```sh
python3 -m http.server 8000
# then open http://localhost:8000/dev/preview.html
```

The page loads the real card file with a mock Home Assistant: lights across a few areas, a simulated candle effect, and controls for theme, latency, a different integration version and failing requests. Reload the page after editing the card. The page keeps the mock lights and candles until you close the tab. The selection is kept in the browser's local storage, like the real card's.

To release a new version, change `version` in `custom_components/orb_control/manifest.json` and `CARD_VERSION` in `custom_components/orb_control/frontend/orb-control-card.js` to the same value; a test fails if they differ. The card shows its version at the bottom, and warns if it differs from the integration Home Assistant is running (usually a cached copy in the browser).

## License

[MIT](LICENSE)
