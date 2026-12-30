# Changelog

## 0.1.0

First release. It has not been tried with a real watch or cuff yet.

- Finds a ScanWatch 2 by itself, asks for its key once, and saves nothing before the watch has accepted the key.
- Reads the watch about once an hour: steps, distance, active calories, sleep with its stages, heart rate, heart rate variability, blood oxygen, respiratory rate, body temperature and battery.
- Reads a BPM Connect blood pressure cuff after a reading, if the cuff can be heard then: blood pressure and pulse of each person, and battery. How a real cuff answers is not known.
- Files every measurement under the hour, the day or the night in which it was made, in Home Assistant's long-term statistics.
- Only reads. Everything that is not on a short list of questions is refused before it is sent.
- Comes with a tool that finds the keys of your own devices in a backup of your own iPhone.
