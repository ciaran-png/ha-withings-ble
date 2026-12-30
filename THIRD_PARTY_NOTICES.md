# Third-party notices

This integration is under the MIT license, see [LICENSE](LICENSE). Parts of it
follow the first three projects below closely, and its tests contain examples
that the last four have published. All five are under the MIT license as well.

| Project | What comes from it |
| --- | --- |
| [sixhobbits/mitwit](https://github.com/sixhobbits/mitwit) by Gareth Dwyer, commit `f673dc66bd3bf75251427979eb95ac97bf9ba2e3` | `custom_components/withings_ble/protocol.py`, `session.py` and `beacon.py`: how messages are built, how to sign in to a watch, how to know it by its key, how to ask for its records, and what they mean |
| [DavidVentura/withouthings](https://github.com/DavidVentura/withouthings) by David Ventura, commit `05688e6f954d5134f760e268e5bab0b53bb67e65` | `custom_components/withings_ble/protocol.py`, `session.py` and `digest.py`: the first message to a watch, what it says of itself, its battery, what its errors mean, and when a sleep ends. Messages in `tests/vectors.json` |
| [pierosavi/withings-local](https://github.com/pierosavi/withings-local), commit `320a7195f36bf1a5a78ebb9f2962f4e3e2650999` | `custom_components/withings_ble/protocol.py` and `beacon.py`: how stored readings are asked for and laid out, and what a device says of itself in a service UUID. Messages in `tests/vectors.json` |
| [rworne/withings-ble-protocol-study](https://github.com/rworne/withings-ble-protocol-study) by Robert Worne, commit `dac47c32de5de0e755eb6d90fe292c830f5444f8` | Messages in `tests/vectors.json` |
| [aliense44/WithingsBridge](https://github.com/aliense44/WithingsBridge), commit `8038fbfc23dfd3484369b21a54b2cd3dce057706` | Values in `tests/vectors.json` |

```
MIT License

Copyright (c) 2026 Gareth Dwyer
Copyright 2026 (withouthings)
Copyright (c) 2026 pierosavi
Copyright (c) 2026 Robert Worne
Copyright (c) 2026 Mateusz "aliense44"

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```
