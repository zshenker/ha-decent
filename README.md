# Decent Espresso for Home Assistant

A Home Assistant integration for the [Decent Espresso](https://decentespresso.com) DE1. It talks to the DE1 app on the machine's tablet through the [Advanced REST API](https://github.com/randomcoffeesnob/decent-advanced-rest-api) extension, over your local network. No cloud is needed.

It can:

- Wake the machine or put it to sleep, for example on a schedule.
- Show its state, temperatures, water level and shot counts.
- Show live pressure, flow and weight while a shot is pulling.
- Show the last shot's numbers, and fire an event when a new shot is saved.
- Change the active profile.
- Link each shot to its page on [Visualizer.coffee](https://visualizer.coffee) (optional).

This is a community project. It isn't made or supported by Decent Espresso.

## Requirements

- The **Advanced REST API** extension installed and enabled in the DE1 app on the tablet. Copy its files to the app's `plugins/advanced_rest_api` folder and enable it under Settings > App > Extensions. See the [extension's instructions](https://github.com/randomcoffeesnob/decent-advanced-rest-api#how-to-use-it). It serves on port 8888 by default.
- The tablet on the same network as Home Assistant, with a fixed IP address (a DHCP reservation works).
- Home Assistant 2026.1 or newer.

These DE1 app extensions are optional:

| Extension | Needed for |
| --- | --- |
| **SDB** (Shot DataBase, bundled with the app) | The **List shots** action with details (beans, grinder, weights, notes for each shot) |
| **DYE** (Describe Your Espresso, bundled with the app) | The **Plan next shot** action, and the bean sensors |
| **Visualizer upload** (bundled with the app), with auto-upload on | Linking shots to Visualizer.coffee |

## Installation

1. In Home Assistant, go to **Settings > Marketplace** and search for **Decent Espresso**. If it isn't listed yet, add this repository as a custom repository from the Marketplace's three-dot menu: `https://github.com/zshenker/ha-decent` (type: Integration).
2. Install **Decent Espresso** and restart Home Assistant.
3. Go to **Settings > Devices & services > Add integration > Decent Espresso**, choose **A Decent DE1 machine**, and enter the tablet's IP address. Leave the port at 8888 and the key empty, unless you changed them in the extension's settings.

## What you get

| Entity | Notes |
| --- | --- |
| **Power** switch | On wakes the machine. Off puts it to sleep. |
| **State**, **Substate** | Sleep, idle, espresso, steam, hot water, flush, descaling, and so on. |
| **Group head**, **mix** and **steam heater temperature** | Only reported while the machine is awake and idle, otherwise unknown. |
| **Water level**, **espresso count**, **steaming count** | From the DE1 app. The last value is kept while the machine sleeps. The app's espresso count includes cleaning runs. |
| **Brews** | Shots that aren't cleaning or calibration runs (espresso, filter, tea, and so on), counted by the integration from each new shot file. Starts at 0; use the **Set brew count** action to include earlier shots. |
| **Tablet battery**, **Tablet charging** | The DE1 app turns the tablet charger on and off to protect its battery. |
| **Profile** select | The profiles the DE1 app shows (hidden ones are left out), by title. |
| **Shot pressure**, **flow**, **weight**, **time**, **basket temperature** | Live, only while a shot is pulling. |
| **Last shot** (time), **profile**, **weight**, **dose**, **ratio**, **duration**, **peak pressure**, **enjoyment** | From the newest shot file. TDS and extraction yield are available but disabled by default. |
| **Last shot on Visualizer** | A short ID for the shot's Visualizer.coffee page, once it's been uploaded and found. The full link is in its **Link** attribute. |
| **Recent brews** | The last 20 brews. Its `shots` attribute lists each one's time, profile, beverage type, dose, weight, ratio, duration, enjoyment and Visualizer link. The list isn't saved in Home Assistant's history. |
| **Shot** event | `shot_completed` when a new shot is saved, and `visualizer_linked` when its Visualizer link is found. The shot's numbers are in the event's attributes. |
| **Refresh profiles** button | Re-reads every profile's title from the tablet. |
| Bean roaster, bean, roast level, roast date | From DYE. Disabled by default. |

Cleaning and calibration runs are saved as shots too. The event's `beverage_type` attribute (`espresso`, `filter`, `cleaning`, `calibrate`, and so on) lets automations skip them.

### Actions

| Action | Does |
| --- | --- |
| `decent_de1.list_profiles` | Lists every profile with its title, and whether it's hidden or active. |
| `decent_de1.get_profile` | Returns one profile, optionally with its file content. |
| `decent_de1.upload_profile` | Adds a profile (in the DE1 app's `.tcl` format), optionally making it active. A profile with the same file name is overwritten. |
| `decent_de1.list_shots` | Lists recent shot IDs. With details, it returns each shot's beans, grinder, weights and notes. This needs SDB, and SDB returns at most the newest 500 shots. |
| `decent_de1.get_shot` | Returns one shot's summary and, optionally, its full data with pressure, flow, weight and temperature curves. |
| `decent_de1.plan_next_shot` | Copies a past shot's beans, grinder and dose into the next shot. Needs DYE. |
| `decent_de1.set_brew_count` | Sets the **Brews** total as of a shot (default: the newest). Newer shots are counted on top. |

### Example: a table of recent brews

A Markdown card can show the Recent brews list with clickable Visualizer links:

```yaml
type: markdown
content: >-
  | When | Profile | Out | Ratio | |

  |:--|:--|--:|--:|:--|

  {%- for s in state_attr('sensor.decent_de1_recent_brews', 'shots') or [] %}

  | {{ as_timestamp(s.time) | timestamp_custom('%a %-d %b %-I:%M %p') }} | {{ s.profile }} | {{ s.drink_weight | round(1) if s.drink_weight is not none }} g | {{ '1:%.1f' % s.ratio if s.ratio else '' }} | {{ '[Visualizer](' ~ s.visualizer_url ~ ')' if s.visualizer_url }} |

  {%- endfor %}
```

### Example: wake the machine on weekday mornings

```yaml
automation:
  - alias: Wake the espresso machine
    triggers:
      - trigger: time
        at: "07:30:00"
    conditions:
      - condition: time
        weekday: [mon, tue, wed, thu, fri]
    actions:
      - action: switch.turn_on
        target:
          entity_id: switch.decent_de1_power
```

## Visualizer.coffee

To link shots to Visualizer, add the integration again, choose **A Visualizer.coffee account**, and sign in with your Visualizer email and password. The password is stored in Home Assistant, like other integrations' credentials. The integration only reads from Visualizer: it never uploads, changes or deletes anything. The DE1 app's Visualizer extension does the uploading.

After each shot, the integration looks for it on Visualizer by its start time (after 1, 5 and 15 minutes). Free Visualizer accounts only list shots from the last month, which is fine for new shots. If the password changes, Home Assistant asks for the new one.

Sign-in with a Visualizer sign-in page (OAuth) is also supported. It appears as a second option once the integration includes a registered Visualizer app.

## How often it polls

The tablet is asked for updates every 60 seconds while the machine sleeps, every 15 seconds while it's awake and idle, and every 2 seconds while a shot, steam or hot water is running. You can change the first two in the integration's options. The shot list is checked after each shot and every 15 minutes. Profile titles are read once and then cached.

## Notes and limits

- The extension serves plain HTTP. If you turn on its authentication key, the key is sent in the URL, so keep the tablet on a trusted network.
- The extension has no commands for steam, hot water or flush, or for machine settings.
- Shot times are taken from each shot's timestamp, so they're correct even if the tablet's time zone is wrong.

## Development

```sh
python3 -m venv .venv
.venv/bin/pip install -r requirements_test.txt
.venv/bin/ruff check custom_components tests
.venv/bin/pytest
```

## Credits

- [Advanced REST API](https://github.com/randomcoffeesnob/decent-advanced-rest-api) by Yannick Dietler, based on Johanna Schander's web API.
- [SDB and DYE](https://github.com/decentespresso/de1app) by Enrique Bengoechea.
- [Visualizer](https://github.com/miharekar/visualizer) by Miha Rekar.

## License

MIT
