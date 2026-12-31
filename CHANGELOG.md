# Changelog

## 0.1.2, 2026-12-31

- When Home Assistant cannot write to its storage folder, a device can still be set up, reloaded, disabled and removed without a restart. Home Assistant 2027.1 raises this error; earlier releases only log it.
- The tests also pass on the beta of Home Assistant 2027.1. It has still not been tried with a real watch or cuff.

## 0.1.1, 2026-12-30

It has not been tried with a real watch or cuff yet, either.

**A watch**

- If the watch leaves one question unanswered, Home Assistant keeps to its hours and pauses, and the other values go on. Before, it came back every 15 minutes, day and night. What is missing is asked for again each time.
- A record that cannot be read is left out, and what comes after it is read.
- A nap or the rest of a night no longer takes the place of the night two days later.
- After some time away, days and nights of which the watch no longer has everything are left out.
- An hour that is filed stays as it is. One late value no longer replaces it.
- Calories are read in both forms in which the watch can send them, and a workout no longer hides the steps of its first minute.
- Values that nobody can have are left out.
- A clock of Home Assistant that was far ahead no longer keeps later days and nights from being filed.
- Settings > Repairs also tells you if the watch was read but had nothing new for three days.

**A cuff**

- Every reading is fetched, also the second of two in a row, and there is another try if the link breaks. A cuff that can be heard for long is visited less and less often. Before, it could be visited every five minutes, or not at all.
- If the cuff does not say how many readings it has, Home Assistant asks for them all the same.
- People get new numbers if the cuff is deleted and added again, so two people never share a graph.

**The setup and the rest**

- A key is no longer called wrong because the watch answered slowly, or because the watch of somebody else was heard first.
- An unexpected error ends the check of the key with a message.
- A message under Settings > Repairs that you ignored stays ignored until its cause is gone.
- The debug log says what was heard during a setup, without the key or an address.
- The diagnostics no longer contain the text of a Bluetooth error, which can have the name of a proxy in it.
- The key finder goes on with the next backup if one is damaged.

## 0.1.0, 2026-12-29

First release. It has not been tried with a real watch or cuff yet.

- Finds a ScanWatch 2 by itself, asks for its key once, and saves nothing before the watch has accepted the key.
- Reads the watch about once an hour: steps, distance, active calories, sleep with its stages, heart rate, heart rate variability, blood oxygen, respiratory rate, body temperature and battery.
- Reads a BPM Connect blood pressure cuff after a reading, if the cuff can be heard then: blood pressure and pulse of each person, and battery. How a real cuff answers is not known.
- Files every measurement under the hour, the day or the night in which it was made, in Home Assistant's long-term statistics.
- Only reads. Everything that is not on a short list of questions is refused before it is sent.
- Comes with a tool that finds the keys of your own devices in a backup of your own iPhone.
