# The key of your watch or cuff

A Withings device gives its measurements only to somebody who has its key: 32
characters that were made when you added the device to the Withings app. The app
keeps the keys on the phone, and a backup of an iPhone contains them. You need
the key once.

Do this with your own device and your own phone. Whoever has the key and is near
the device can read it, so treat the key like a password.

With an Android phone, go to [Android](#android).

## 1. Back up the iPhone to your computer

A backup in iCloud does not help here. Open the Withings app once and let it
sync. Then connect the iPhone to the computer with a cable.

- **Mac:** open the Finder and choose the iPhone in the sidebar.
- **Windows:** open the **Apple Devices** app or iTunes, and choose the iPhone.

Under **General**, choose to back up all of the data on the iPhone to this
computer. Turn on **Encrypt local backup** and choose a password that you will
remember: the phone uses it for later backups too. Then choose **Back Up Now**.

The key finder also reads a backup without encryption. But such a backup leaves
everything that is on your phone unprotected on the computer.

## 2. Run the key finder

Open [find_withings_key.py](../tools/find_withings_key.py), choose **Download
raw file**, and run it in a terminal. It needs Python 3.9 or newer. It has not
been tried with a real backup yet, so please
[report](https://github.com/ciaran-png/ha-withings-ble/issues/new/choose) how it
goes, without the key.

- **Mac:** `python3 ~/Downloads/find_withings_key.py`

  If the Mac offers to install the command line developer tools, accept: Python
  comes with them.
- **Windows:** `py Downloads\find_withings_key.py`

  For an encrypted backup it also needs the Python package `cryptography`. It
  tells you how to install it.

It names the phone and the day of the backup, asks for the password of the
backup, and says which devices it found. It asks again before it shows the keys.
It only reads the backup, changes nothing in it, and sends nothing anywhere. The
password is not kept.

| It says | What to do |
| --- | --- |
| There is no iPhone backup here | Make one first. If it is in another place, add `--backup` and the folder |
| This computer does not let the terminal read the backups | On a Mac, open **System Settings > Privacy & Security > Full Disk Access**, turn on the terminal, and start it again. Turn it off again when you are done |
| This password does not open the backup | It is the password of the backup, not the code of the phone |
| This backup cannot be read | It is damaged, or was not finished. The key finder goes on with the next one. If there is no other, make a new one |
| There is no key of a Withings device in this backup | Use a backup of the iPhone that has the Withings app |

## 3. Give the key to Home Assistant

Paste the key into the setup of the device, then close the terminal. If there is
a colon in the middle, paste both parts: such a device has two keys.

If the backup is not encrypted and you do not need it, delete it under **Manage
Backups** in the window where you made it.

## A new key

A device gets a new key when it is removed from the Withings app and added
again. Make a new backup and run the key finder again. In Home Assistant, go to
**Settings > Devices & services > Withings BLE**. Each device has two rows
there. Choose **Reconfigure** in the three-dot menu of the upper one. Your
entities and their history stay.

## Android

An Android phone can write down its Bluetooth traffic, and the Withings app
sends the key to a watch each time it syncs. MitWit, an Android app that reads a
ScanWatch 2, describes
[how to get the key this way](https://github.com/sixhobbits/mitwit#getting-your-watch-secret).
The key is what its tool prints in quotes. This has not been tried here, and
nobody has shown it for a cuff.
