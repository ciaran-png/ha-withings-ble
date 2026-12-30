# Withings BLE for Home Assistant

[![HACS: custom repository](https://img.shields.io/badge/HACS-custom%20repository-41BDF5.svg)](https://hacs.xyz/docs/faq/custom_repositories/)
[![Validate](https://github.com/ciaran-png/ha-withings-ble/actions/workflows/validate.yml/badge.svg)](https://github.com/ciaran-png/ha-withings-ble/actions/workflows/validate.yml)
[![Tests](https://github.com/ciaran-png/ha-withings-ble/actions/workflows/ci.yml/badge.svg)](https://github.com/ciaran-png/ha-withings-ble/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

Reads a Withings ScanWatch 2 over Bluetooth and shows it in Home Assistant:
steps, sleep, heart rate, heart rate variability, blood oxygen, respiratory
rate, body temperature and battery. You enter the key of the watch once. From
then on Home Assistant reads the watch about once an hour, and files every
measurement under the hour in which it was made. You keep using the Withings
app. A BPM Connect blood pressure cuff can be added as well, as an experiment.

Home Assistant also comes with a
[Withings integration](https://www.home-assistant.io/integrations/withings/) of
its own. Use that one for everything your Withings account has, over the
internet. Use this one if Home Assistant should read your watch or cuff itself,
over Bluetooth at home. You can have both.

<p align="center">
  <img src="docs/images/dashboard.png" alt="A Home Assistant dashboard for a watch and a cuff: the figures of last night and of today, sleep stages and steps over two weeks, heart rate hour by hour, and the blood pressure of two people" width="860">
  <br>
  <sub>All pictures show simulated devices with made-up values.</sub>
</p>

## How well is it tested?

**Version 0.1.1 has not been tried with a real watch or cuff yet.** It is built
on what other projects found out about these devices, see [Credits](#credits).
The tests run it against a simulated watch and a simulated cuff, on Home
Assistant 2026.10.4 and 2026.12.3.

| With a real device | Result |
| --- | --- |
| ScanWatch 2 | Not tested yet. Two other projects read this watch in a similar way, from an Android phone |
| BPM Connect | Not tested yet, and it may not work, see below |
| Next to the Withings app | Not tested yet |
| Through an ESPHome Bluetooth proxy | Not tested yet |
| Through a Bluetooth adapter in the Home Assistant machine | Not tested yet |
| Key finder, with a real backup | Not tested yet |

**The cuff is an experiment.** Nobody has shown yet how a BPM Connect answers
when it is asked for its readings. Home Assistant asks in the way that scales
from Withings understand. The cuff may also be silent on Bluetooth after a
reading: [another project](https://github.com/aeble/sphygmo) notes that a BPM
Connect can only be heard while it is being set up, and sends its readings over
Wi-Fi.

A [report](https://github.com/ciaran-png/ha-withings-ble/issues/new/choose) is
welcome, whether it works or not.

## What you need

- A ScanWatch 2 or a BPM Connect that is set up with the Withings app. Other
  models are not supported: nobody has shown that they can be read in this way.
- Home Assistant 2026.10 or newer.
- Bluetooth close to where you wear the watch or use the cuff: an adapter in the
  Home Assistant machine, or an ESP32 as an
  [ESPHome Bluetooth proxy](https://esphome.io/components/bluetooth_proxy.html)
  with `active: true`.
- The key of the device. To get it you need, once, the phone with the Withings
  app. For an iPhone you also need a Mac or a Windows computer.
  [How to find the key](docs/key.md)

## What you get

### Watch

| Entity | What it shows |
| --- | --- |
| Heart rate, Blood oxygen, Respiratory rate, Body temperature | The newest value that the watch has stored |
| Heart rate variability | The same, in milliseconds (RMSSD) |
| Steps today, Distance today, Active calories today | What the watch has counted since midnight, as far as it was read. The calories are those of moving |
| Sleep start, Sleep end, Time asleep | The longest sleep of the last night. Less than half an hour does not count |
| Deep sleep, Light sleep, REM sleep, Awake | As the watch itself sorted the night |
| Battery | The charge when the watch was last read |
| Nearby | Whether Home Assistant heard the watch in the last 15 minutes |
| Last read, Newest measurement | When the watch was last read, and how recent its data is |

The button **Read now** reads the watch without waiting for the next time.

The values in the first two lines have the attribute `measured_at`: they can be
some hours old when they arrive. The sensors for a night have the attribute
`night`, the day on which you woke up, and appear once a whole night was read.

A sensor stays unknown if the watch has nothing for it. It becomes unavailable
if the watch did not answer that question for three days. If the watch was not
read at all for three days, or was read and had nothing new, Home Assistant
tells you under **Settings > Repairs**.

### Cuff

| Entity | What it shows |
| --- | --- |
| Systolic blood pressure, Diastolic blood pressure, Pulse | The last reading. All three belong to the same one |
| Last measurement | When it was taken |
| Battery | The charge when the cuff was last read |
| Last read | When the cuff was last read |

The values have the attributes `measured_at` and `person`. The cuff knows people
by numbers. Home Assistant calls them 1, 2 and so on, in the order in which they
appear, or `guest`. If the cuff does not say whose reading it is, `person` is
empty. If you delete the cuff and add it again, everybody gets a new number: the
old graphs stay, and nobody can tell any more who was who.

A cuff does not say whether it has a new reading. Home Assistant reads it as
soon as it hears it, and once more after one minute, two, four and so on, up to
every four hours, for as long as it can be heard. A new reading starts this
over. If the cuff falls asleep first, the reading comes the next time you use
it.

To have something happen after a reading, use **Last measurement** as the
trigger of an automation. Blood pressure and pulse are up to date at that
moment. The sensor is also unavailable for a moment when Home Assistant starts,
so leave that out. In YAML:

```yaml
triggers:
  - trigger: state
    entity_id: sensor.bpm_connect_last_measurement
    not_from: unavailable
    not_to: [unavailable, unknown]
actions:
  - action: persistent_notification.create
    data:
      message: >-
        {{ states("sensor.bpm_connect_systolic_blood_pressure") }} /
        {{ states("sensor.bpm_connect_diastolic_blood_pressure") }}
```

### Graphs with the right times

All values arrive late. In the long-term statistics each one is filed under the
hour, the day or the night in which it was measured. If Home Assistant did not
hear the watch for some days, it asks for up to 30 days when it hears it again.
How long a watch keeps its records is not known. The first read brings the last
24 hours.

To see them, add a **Statistics graph** card and search for the name of the
device:

- By the hour: heart rate, heart rate variability, blood oxygen, respiratory
  rate, body temperature, and the blood pressure and pulse of each person.
- By the day: steps, distance and active calories. A day is there when it is
  over.
- By the night: time asleep, deep, light and REM sleep, and awake.

The names end in "per day" or "per night" for the last two. Choose **Day** as
the period for them. A day or a night of which the watch no longer has
everything is left out. Temperatures are in °C there, and distances in km.

The history of the sensors themselves only shows when a value was read.

## What it does not do

- **It is not a medical device.** Do not use the values for diagnosis or
  treatment. For your blood pressure, go by the display of the cuff.
- **No ECG and no heart rhythm results.** Home Assistant does not ask for them.
- **No scores.** You see what the device has measured, not what the app works out
  from it.
- **Not always the numbers of the app.** The app picks and averages in its own
  way.
- **No settings.** The clock, the alarms, the setup of the device and its
  updates stay with the app.
- **No scales.** For a scale, look at
  [withings-local](https://github.com/pierosavi/withings-local).

## Installation

### Marketplace or HACS

[![Open your Home Assistant instance and open this repository in HACS.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=ciaran-png&repository=ha-withings-ble&category=integration)

On Home Assistant 2026.11 and newer, with the built-in Marketplace:

1. Go to **Settings > Marketplace**, choose **Add from link** and enter
   `https://github.com/ciaran-png/ha-withings-ble`. Home Assistant asks you to
   connect a GitHub account for repositories outside the catalog.
2. Install **Withings BLE**. If Home Assistant asks for a restart, restart it.

On Home Assistant 2026.10, with HACS:

1. In HACS, open the menu, choose **Custom repositories** and add
   `https://github.com/ciaran-png/ha-withings-ble` as an **Integration**.
2. Open **Withings BLE**, choose **Download** and restart Home Assistant.

### Manual

Copy `custom_components/withings_ble` into the `custom_components` folder of
your Home Assistant configuration and restart Home Assistant.

## Setup

1. [Find the key](docs/key.md) of your watch.
2. Open the Withings app and let it sync. Then turn Bluetooth off on the phone.
   On an iPhone do this in **Settings**: the button in Control Center only
   pauses it.
3. Bring the watch within about 10 feet of the Bluetooth adapter or proxy.
4. In Home Assistant, go to **Settings > Devices & services**. The watch shows
   up under **Discovered**: choose **Add**. If it does not, choose **Add
   integration** and search for **Withings BLE**.
5. Enter the key. Home Assistant waits until it hears the watch, checks the key,
   and reads the last 24 hours. This can take up to 5 minutes. Nothing is saved
   before the watch has accepted the key.
6. Turn Bluetooth on the phone back on.

<p align="center">
  <img src="docs/images/setup.png" alt="The step of the setup that asks for the key" width="480">
</p>

**With a cuff** it is the same, but a cuff sleeps until you take a reading. The
setup tells you when to take one.

Each device has its own key, so add a watch and a cuff one after the other. If
you have two watches, give each its own name: both start out as ScanWatch 2.

Watches of other people can show up under **Discovered** too. Choose **Ignore**
for those. Home Assistant then offers no other watch by itself. Choose **Add
integration** for your own.

There are no options. If a device has a new key, go to **Settings > Devices &
services > Withings BLE**. Each device has two rows there. Choose
**Reconfigure** in the three-dot menu of the upper one.

## Next to the Withings app

The watch appears to talk to one device at a time. While Home Assistant reads
it, the phone waits.

- Home Assistant connects about once an hour, for a minute at most. The first
  read can take two.
- Between 11 p.m. and 7 a.m. it leaves the watch alone, unless the watch was not
  read for 12 hours.
- If the watch announces that it wants to sync with the phone, Home Assistant
  waits for 10 minutes first.
- If a read fails, Home Assistant waits for 15 minutes, then longer, up to four
  hours. If the watch only leaves out a part, it is up to one hour.
- [MitWit](https://github.com/sixhobbits/mitwit), an Android app that reads a
  ScanWatch 2 in a similar way, reports that the Withings app keeps working
  alongside it.
- On Withings scales the app removes readings once it has taken them. The cuff
  may do the same, so Home Assistant can miss a reading that the phone took
  first.
- If something is missing in the app or the app no longer finds the device,
  choose **Disable** in the menu where **Reconfigure** is, and open the app
  again. Please report it.

## What is sent to the device

It only reads. It never deletes anything and never changes the clock or a
setting. These are all the messages that it can send, in hexadecimal:

| To a watch | Bytes |
| --- | --- |
| Say hello | `01 0101 0010 012a 0006 01 01 007b23d5 0928 0002 0023` |
| Prove that Home Assistant has the key, and ask for the same proof | `01 0128 0040 0123 0015 14`, 20 bytes, `0122 0023 11`, 17 bytes, `10`, 16 bytes |
| Ask for the battery | `01 0504 0000` |
| Ask for steps and sleep | `01 0506 000f 0506 0006`, 4 bytes, `0000 0961 0001 03` |
| Ask for the heart rate | `01 0928 000a 0506 0006`, 4 bytes, `0000` |
| Ask for the blood oxygen | `01 0978 0012 0506 0006`, 4 bytes, `0000 0515 0004 00000008` |
| Ask for the body temperature | `01 0978 0012 0506 0006`, 4 bytes, `0000 0515 0004 0000000a` |
| Ask for the heart rate variability | `01 0978 0012 0506 0006`, 4 bytes, `0000 0515 0004 0000000b` |
| Ask for the respiratory rate | `01 0978 0012 0506 0006`, 4 bytes, `0000 0515 0004 0000000c` |
| Say goodbye | `01 0110 0000` |

| To a cuff | Bytes |
| --- | --- |
| Say hello | `01 0101 0010 012a 0006 01 01 0c139258 0928 0002 0022` |
| Prove that Home Assistant has the key, and ask for the same proof | `01 0128 0040 0123 0015 14`, 20 bytes, `0122 0023 11`, 17 bytes, `10`, 16 bytes |
| Ask how many readings there are | `01 010f 0006 0114 0002 0000` |
| Ask for the readings | `01 010f 0006 0114 0002 0100` |
| Ask for the battery | `01 0105 0000` |
| Say goodbye | `01 0110 0000` |

The 4 bytes say from when on Home Assistant wants the records. The 20 bytes are
the proof, the 17 bytes the address of the device, and the 16 bytes a random
number.

Nothing else can be sent: every message is compared with this list first. After
the setup, a device with another address gets neither a proof nor a question.

## Privacy

- The integration talks to the device over Bluetooth and to nothing else.
- Home Assistant stores the key unencrypted. Keep your backups private.
- Everybody who can open your Home Assistant can see the measurements. If
  somebody else wears the watch or uses the cuff, ask them first.
- The diagnostics download contains no key, no address, no name and no
  measurements.

## Help

| What you see | What to do |
| --- | --- |
| The watch is not found | Put it next to the adapter or proxy, turn Bluetooth off on the phone for a few minutes, and press the button of the watch once. A proxy needs `active: true`. If that does not help, look for an update of the watch in the Withings app: older firmware announces itself in another way |
| The key is not accepted | Use a backup that was made after the device was last added to the Withings app. If the key finder shows several keys, take the one of this device |
| Values are old | Look at **Last read**. A watch is only read where Home Assistant hears it, so it helps to have a proxy where you spend the most time |
| The watch is read, but nothing new arrives | Its clock may be wrong after its battery was empty. Open the Withings app once, with the watch close to the phone, and let it sync |
| A value stays unknown | Some values only come after a night with the watch on. If one never appears, your watch may not measure it |
| The cuff is not found | It may send its readings over Wi-Fi only. See [How well is it tested?](#how-well-is-it-tested) |
| A blood pressure reading is missing | The phone may have taken it first, or the cuff fell asleep too soon. See [Cuff](#cuff) and [Next to the Withings app](#next-to-the-withings-app) |

If that does not help, please open an
[issue](https://github.com/ciaran-png/ha-withings-ble/issues/new/choose):

1. Go to **Settings > Devices & services > Withings BLE** and choose **Enable
   debug logging** in the menu at the top.
2. Do what goes wrong, then turn debug logging off and download the log.
3. On the page of the device, choose **Download diagnostics**.

The diagnostics are fit to be attached. The log is that of all of Home
Assistant, so only copy the lines that mention `withings_ble`.

If the setup fails, there is no such page yet. Go to **Settings > Tools >
Actions**, choose **YAML mode**, enter this and choose **Perform action**:

```yaml
action: logger.set_level
data:
  custom_components.withings_ble: debug
```

Then try the setup again. The lines are in **Settings > System > Logs**: choose
**Show raw logs** in the three-dot menu there. They say what Home Assistant
heard and how far it got, without the key or an address.

## Remove

Go to **Settings > Devices & services > Withings BLE** and choose **Delete** in
the menu where **Reconfigure** is. The key goes with it. On the device itself
there is nothing to undo.

The measurements stay in the long-term statistics. To delete them too:

1. Go to **Settings > Tools > Statistics** and search for the name of the
   device.
2. Choose the button to the left of the search field, **Enter selection mode**,
   and select the rows.
3. Choose **Delete selected statistics**.

## Development

This needs Python 3.14.2 or newer.

```
pip install -r requirements_test.txt
pytest
python dev/demo.py 8765
```

The last line starts a throwaway Home Assistant with a simulated watch and cuff
on your own computer. It uses no Bluetooth, and its folder is deleted when you
stop it. If the frontend of Home Assistant is missing, it says which version to
install.

## Credits

Other people worked out how these devices talk, and shared it. Thank you.

- [sixhobbits/mitwit](https://github.com/sixhobbits/mitwit) by Gareth Dwyer
  (MIT). How to sign in to a ScanWatch 2, how to know it by its key, and how its
  records are asked for and read. The code here that does this began as a
  translation of this Android app.
- [DavidVentura/withouthings](https://github.com/DavidVentura/withouthings) by
  David Ventura (MIT). What the messages, the errors and the sleep levels of a
  ScanWatch 2 mean.
- [pierosavi/withings-local](https://github.com/pierosavi/withings-local)
  (MIT). How stored readings are asked for and laid out, worked out on scales.
- [rworne/withings-ble-protocol-study](https://github.com/rworne/withings-ble-protocol-study)
  by Robert Worne (MIT). What a BPM Connect answers while it is being set up, and
  under which names the app stores the two keys.
- [aliense44/WithingsBridge](https://github.com/aliense44/WithingsBridge) (MIT).
  Examples of readings for the tests.
- [SureshotM6/scanwatch_ble](https://github.com/SureshotM6/scanwatch_ble) by
  Matt Cowell (MIT). Which service the watch has with older firmware.
- [rworne/withings-local-bridge](https://github.com/rworne/withings-local-bridge)
  by Robert Worne (MIT). Where an iPhone backup has the files of the app, and how
  an encrypted backup is opened.
- [joostlek/python-withings](https://github.com/joostlek/python-withings) by
  Joost Lekkerkerker (MIT). The numbers of the models.

## License

MIT, see [LICENSE](LICENSE). Copyright (c) 2026 Ciarán Trevino. The notices of
the projects whose work is included are in
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

Independent project, not affiliated with Withings. Withings, ScanWatch and BPM
Connect are trademarks of their owner and are used here only to say which
devices this works with.
