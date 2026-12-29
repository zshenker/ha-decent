# Decent Espresso for Home Assistant

A Home Assistant integration for the [Decent Espresso](https://decentespresso.com) DE1. It talks to the app on the machine's tablet over your local network, with no cloud needed. Either app works:

- **[Decaid](https://github.com/decentespresso/decaid)**, Decent's newer app, through its built-in REST API.
- **The DE1 app**, through the [Advanced REST API](https://github.com/randomcoffeesnob/decent-advanced-rest-api) extension.

The integration finds out which one is running, and follows if you switch between them.

![A Home Assistant dashboard with the DE1's power, state, profile, water level and wake schedule, a Stop button, the last shot's numbers, and the steam and hot water settings](https://raw.githubusercontent.com/zshenker/ha-decent/main/images/dashboard.png)

*An example dashboard, built with Home Assistant's standard cards.*

It can:

- Wake the machine or put it to sleep, for example on a schedule.
- Show its state, temperatures, water level and shot counts.
- Show live pressure, flow and weight while a shot is pulling.
- Show the last shot's numbers, and fire an event when a new shot is saved.
- Change the active profile.
- Stop a shot, steam or hot water, and change the steam and hot water settings (with Decaid).
- Link each shot to its page on [Visualizer.coffee](https://visualizer.coffee) (optional).

This is a community project. It isn't made or supported by Decent Espresso.

## Requirements

- On the tablet, one of:
  - **Decaid** (tested with 0.9.4 and 0.9.6 beta). Its API is on port 8080 and needs no setup.
  - **The DE1 app** with the **Advanced REST API** extension installed and enabled. Copy its files to the app's `plugins/advanced_rest_api` folder and enable it under Settings > App > Extensions. See the [extension's instructions](https://github.com/randomcoffeesnob/decent-advanced-rest-api#how-to-use-it). It serves on port 8888 by default.
- The tablet on the same network as Home Assistant, with a fixed IP address (a DHCP reservation works).
- Home Assistant 2026.1 or newer.

These DE1 app extensions are optional (Decaid has these features built in):

| Extension | Needed for |
| --- | --- |
| **SDB** (Shot DataBase, bundled with the app) | The **List shots** action with details (beans, grinder, weights, notes for each shot) |
| **DYE** (Describe Your Espresso, bundled with the app) | The **Plan next shot** action, and the bean sensors |
| **Visualizer upload** (bundled with the app), with auto-upload on | Linking shots to Visualizer.coffee |

## Installation

1. Find **Decent Espresso**:
   - Home Assistant 2026.11 or newer: go to **Settings > Marketplace** and search for it.
   - Older versions: install [HACS](https://hacs.xyz), open it and search for it there.
2. Install **Decent Espresso** and restart Home Assistant.
3. Go to **Settings > Devices & services > Add integration > Decent Espresso**, choose **A Decent DE1 machine**, and enter the tablet's IP address. Leave the ports at 8080 (Decaid) and 8888 (DE1 app) and the key empty, unless you changed them.

## What you get

| Entity | Notes |
| --- | --- |
| **Power** switch | On wakes the machine (and does nothing if it's awake, so it never stops a shot). Off puts it to sleep; that's refused while a shot, steam, water or cleaning is running. |
| **State**, **Substate** | Sleep, idle, espresso, steam, hot water, flush, descaling, and so on. |
| **Group head**, **mix** and **steam heater temperature** | Only reported while the machine is awake and idle (with Decaid, also while heating), otherwise unknown. |
| **Water level** | In mL. Decaid reports the tank height in mm, which is converted with the DE1 app's table. The last value is kept while the machine sleeps. |
| **Espresso count**, **steaming count** | The DE1 app only: its own counters, which include cleaning runs. |
| **Brews** | Shots that aren't cleaning or calibration runs (espresso, filter, tea, and so on), counted by the integration from each new shot. Starts at 0; use the **Set brew count** action to include earlier shots. The count carries on if you switch apps. |
| **Tablet battery**, **Tablet charging** | The app turns the tablet charger on and off to protect its battery. |
| **Profile** select | The profiles the app shows (hidden ones are left out), by title. With Decaid, choosing one puts it into Decaid's workflow, as its skins do. |
| **Shot pressure**, **flow**, **weight**, **time**, **basket temperature** | Live, only while a shot is pulling. Shot weight needs a Bluetooth scale connected to the app. They update every 5 seconds by default (see **Live shot values** below). |
| **Last shot** (time), **profile**, **weight**, **dose**, **ratio**, **duration**, **peak pressure**, **enjoyment** | From the newest shot. Enjoyment is 0-100 (Decaid's 0-10 ratings are scaled). TDS and extraction yield are available but disabled by default. |
| **Last shot on Visualizer** | A short ID for the shot's Visualizer.coffee page, once it's been uploaded and found (or, with Decaid, as soon as Decaid's Visualizer plugin has uploaded it). The full link is in its **Link** attribute. |
| **Recent brews** | The last 20 brews. Its `shots` attribute lists each one's time, profile, beverage type, dose, weight, ratio, duration, enjoyment and Visualizer link. The list isn't saved in Home Assistant's history. With Decaid, changes made to these shots later (final weight, rating, Visualizer link) are picked up within 15 minutes. |
| **Shot** event | `shot_completed` when a new shot is saved, and `visualizer_linked` when its Visualizer link is found. The shot's numbers are in the event's attributes. |
| **Refresh profiles** button | Re-reads every profile's title from the tablet. |
| Bean roaster, bean, roast level, roast date | From DYE, or Decaid's coffee settings (roaster and bean only). Disabled by default. |

With Decaid there are also:

| Entity | Notes |
| --- | --- |
| **Wake schedule** switches, **Wake schedule time** | One of each per wake schedule in Decaid's presence settings, numbered in the order they were first seen. The switch turns the schedule on or off; its attributes list the days and how long it keeps the machine awake. The time entity changes when it wakes (in the tablet's time zone). Schedules added in Decaid appear on their own; deleted ones become unavailable. Add or delete schedules in Decaid. |
| **Auto-sleep after** | Minutes the idle machine stays awake before Decaid puts it to sleep (0: never). |
| **Dose**, **Target yield**, **Grinder**, **Grinder setting** | The next shot's recipe, from Decaid's workflow. |
| **Scale connected**, **Scale battery** | The Bluetooth scale connected to Decaid. Its weight is only shown during a shot (as **Shot weight**), to avoid writing to the database while you weigh beans. The battery keeps its last reading while the scale is off, also across restarts. |
| **Tare scale** button | Zeroes the scale. Unavailable while no scale is connected. |
| **Stop** button | Stops the shot, steam, hot water, flush, cleaning or descaling that is running. Does nothing otherwise, so it never wakes a sleeping machine. |
| **Steam target temperature**, **duration**, **flow** | Decaid's steam settings. A temperature of 0 means steam is turned off in Decaid; setting 135 °C or more turns it on. |
| **Hot water temperature**, **volume**, **duration**, **flow** | Decaid's hot water settings. |

Entities only one app has (for example the DE1 app's **Espresso count**, or Decaid's scale and wake schedules) are created only while the tablet runs that app, and removed when it switches to the other one.

Cleaning and calibration runs are saved as shots too. The event's `beverage_type` attribute (`espresso`, `filter`, `cleaning`, `calibrate`, and so on) lets automations skip them.

### Actions

| Action | Does |
| --- | --- |
| `decent_de1.list_profiles` | Lists every profile with its ID, title, and whether it's hidden or active. |
| `decent_de1.get_profile` | Returns one profile, optionally with its content (DE1 app: by file name, `.tcl`; Decaid: by ID or title, JSON). |
| `decent_de1.upload_profile` | DE1 app only. Adds a profile (in the DE1 app's `.tcl` format), optionally making it active. A profile with the same file name is overwritten. |
| `decent_de1.list_shots` | Lists recent shot IDs. With details, it returns each shot's beans, grinder, weights and notes. With the DE1 app this needs SDB, which returns at most the newest 500 shots. |
| `decent_de1.get_shot` | Returns one shot's summary and, optionally, its full data with pressure, flow, weight and temperature curves. |
| `decent_de1.plan_next_shot` | DE1 app only. Copies a past shot's beans, grinder and dose into the next shot. Needs DYE. |
| `decent_de1.set_brew_count` | Sets the **Brews** total as of a shot (default: the newest). Newer shots are counted on top. |
| `decent_de1.rate_shot` | Decaid only. Sets a shot's enjoyment (0-100, stored by Decaid as 0-10) and/or tasting notes. Rates the last shot unless you give a shot ID. Handy from a dashboard button right after a shot. |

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

(With Decaid, its own wake schedules do this without Home Assistant, and you can switch and retime them from Home Assistant: see the **Wake schedule** entities.)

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

To link shots to Visualizer, add the integration again, choose **A Visualizer.coffee account**, and sign in with your Visualizer email and password. The password is stored in Home Assistant, like other integrations' credentials. The integration only reads from Visualizer: it never uploads, changes or deletes anything. The app's Visualizer extension (DE1 app) or plugin (Decaid) does the uploading.

After each shot, the integration looks for it on Visualizer by its start time (after 1, 5 and 15 minutes). Free Visualizer accounts only list shots from the last month, which is fine for new shots. If the password changes, Home Assistant asks for the new one.

## How often it updates

**DE1 app:** the tablet is asked for updates every 60 seconds while the machine sleeps, every 15 seconds while it's awake and idle, and at the live update rate (below) while a shot, steam or hot water is running. Profile titles are read once and then cached.

**Decaid:** the integration also follows Decaid's live feeds (WebSockets on the same port), so changes show up as they happen:

- A new machine state (waking, sleeping, a shot starting or ending) is read at once.
- Live shot values (pressure, flow, weight, ...) update at the live update rate (below), only while a shot is pulling. Decaid sends machine frames several times a second, even while the machine sleeps; the rest are dropped, so Home Assistant's database isn't written to more than needed.
- Water level, tablet battery and the chosen profile and coffee update at most every 30 seconds.
- A finished shot is picked up as soon as Decaid has saved it.

It still polls as above, but at the idle rate during a shot, in case a feed misses something, and if a feed drops it's reopened after a pause that grows up to 5 minutes. The diagnostics download lists which feeds are open.

With either app, the shot list is checked after each shot and every 15 minutes.

**Options:** the sleep and idle intervals, and **Live shot values**: how often the live shot sensors update during a shot: every 1, 2, 5 (default) or 10 seconds, or off (only the last-shot sensors, after the shot). Each update writes to Home Assistant's database, so the default is gentle on an SD card while a shot is still easy to follow.

To keep the live shot sensors out of Home Assistant's history entirely, add a recorder exclusion, for example:

```yaml
recorder:
  exclude:
    entity_globs:
      - sensor.decent_de1_shot_*
```

If the app stops answering and the other app answers instead, the integration reloads onto it (checked at most once a minute).

## Notes and limits

- Both apps serve plain HTTP on your network. Decaid's machine API has no authentication; the DE1 app's extension can use a key, which is sent in the URL. Keep the tablet on a trusted network.
- It can't start a shot, steam, hot water or a flush, on purpose: they run hot water or steam, so someone should be at the machine.
- Decaid shots imported from the DE1 app are matched by time, so a Brews count kept under the DE1 app doesn't count them again.
- Shot times are taken from each shot's timestamp, so they're correct even if the tablet's time zone is wrong.

## Help and feedback

Found a bug or have an idea? [Open an issue](https://github.com/zshenker/ha-decent/issues/new/choose). For bugs, attach the diagnostics file: **Settings > Devices & services > Decent Espresso**, then **Download diagnostics** from the DE1's three-dot menu.

Tested on a DE1Pro. Reports from other models are welcome.

## Development

```sh
python3 -m venv .venv
.venv/bin/pip install -r requirements_test.txt
.venv/bin/ruff check custom_components tests
.venv/bin/pytest
```

## Credits

- [Decaid](https://github.com/decentespresso/decaid) by Decent Espresso.
- [Advanced REST API](https://github.com/randomcoffeesnob/decent-advanced-rest-api) by Yannick Dietler, based on Johanna Schander's web API.
- [SDB and DYE](https://github.com/decentespresso/de1app) by Enrique Bengoechea.
- [Visualizer](https://github.com/miharekar/visualizer) by Miha Rekar.

## License

MIT
