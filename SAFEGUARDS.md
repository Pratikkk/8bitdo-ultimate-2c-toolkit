# Safeguards

These are the checks the app makes before and while it writes to the controller or the dongle. They are enforced in the code, not just recommended. For the warranty and the risks of using the app, see the [disclaimer](DISCLAIMER.md).

## The controller

- **Protected memory.** The app writes nothing below `0x6000`, where the bootloader lives, or at or above `0x73000`, where the configuration, the MAC address, the calibration and the Bluetooth pairings live. The bootloader is what runs update mode, so you can always restore.
- **The firmware's own records.** Saving a Home ring level, an L4 or R4 mapping or the dead zone switch makes the firmware rewrite its own settings record at `0x73000`, as it already does for its other settings. Saving the settings makes it write its own record at `0x7a000`, which is blank on an original controller. With Several Bluetooth devices, it keeps its channels in a record at `0x7b000`, also blank on an original controller, and pairing a channel again deletes that channel's previous pairing. The app itself never writes there.
- **A backup of the same controller.** A write needs a backup of that very unit: its bootloader must match, and so must its MAC address, allowing for the small change each new pairing makes.
- **The right firmware.** The controller must be running the original firmware 1.09, with or without the tweaks.
- **A pending update.** If the controller has a firmware update pending, the app refuses to install the tweaks.
- **Never the dongle.** The controller's steps never write to the dongle. The app tells them apart by the bootloader's identity, the USB version and how the flash reads back.
- **Checked edits.** Each tweak is a set of byte edits to the original firmware 1.09, and every edit checks the original bytes it replaces before writing.
- **Names are only text.** The Bluetooth name and the name over cable are the only bytes you choose. Each must be 1 to 27 (Bluetooth) or 38 (cable) printable ASCII characters, goes only into the places that hold that name and its length, which are written from it, and is read back as installed only when all of them agree. Everything else is still checked byte for byte.
- **Restoring 8BitDo's 1.09.** The original firmware is downloaded from 8BitDo's update server, only when you ask, and checked against its known SHA-256. The app only restores it if the controller really is on 1.09, which it reads from the update record or, if that is blank, identifies by the hash of bank A or bank B. If the version can't be determined, it refuses.
- **Update mode only to write.** *Check First* reads the controller by cable and leaves it running. To write, the app first checks that the device isn't the dongle, then puts the controller in update mode and checks everything again there, through the bootloader, before it erases anything. After a verified write, it restarts the controller into its new firmware.
- **An interrupted write.** If a write stops after erasing, the controller stays in update mode, the app says so, and Restore still works there. Unplugging the cable doesn't leave update mode; holding Home for about 12 seconds with the cable out does.
- **The last resort.** *Install Firmware 1.09 Anyway…*, in the Diagnostics tab, can override an unknown version, behind a warning and a confirmation that spells out the risks. It never overrides a version that is known to be different. It needs the controller put in update mode by hand, with LB + RB, because firmware that can't be identified may not know the command the app uses to enter it.

## The dongle

- **A backup of the same dongle.** A write needs a backup of that very dongle: its bootloader and its calibration must match.
- **Names are only text.** The dongle's names in X-input and D-input are the only bytes you choose: 1 to 38 or 36 printable ASCII characters, written only where that name and its length live, and read back as installed only when they agree. Everything else is checked against 8BitDo's 1.03 by hash.
- **Only the firmware.** The app only rewrites the firmware (`0x6000`-`0x10000`), and writes the app header last. It never writes the update record, the second firmware copy, the calibration or the licence sector.
- **Update mode is checked.** The app puts the dongle in update mode by itself, and checks there that its update-mode code and calibration match the backup before it erases anything. After writing, it reads the firmware back and restarts the dongle.
- **An interrupted write.** If a write stops before the header is written, the dongle stays in update mode, the app says so, and Restore still works.
- **Restoring 8BitDo's 1.03.** The original firmware is rebuilt from your backup and checked against its known SHA-256, so nothing is downloaded.
- **Not while in use.** With the controller connected through the dongle, the app reads the dongle but changes nothing. Turn the controller off first.
