# Tasks: usb-serial

Kiro wrote requirements.md and design.md for this spec, then hit its monthly
credit limit. Claude Code wrote the code and tests below from those two files
on 12-01, and the commit says so.

- [x] **1** `ConfigModeError` and `LoginFailedError` in `src/igor/errors.py`. *(US-9 AC-4, US-10)*
- [x] **2** `serial_device` and `baud` (default 115200) on `DeviceRecord`; `InventoryError` when a usb-serial entry has no `serial_device`. *(US-13 AC-1 to AC-3)*
- [x] **3** `tests/test_usb_serial.py`: a pty pair as the serial line with a scripted console thread; login, already logged in, EdgeOS and IOS config mode, silent console, rejected login, banner line ending in `#`, pager, password hygiene, missing credentials, missing device, device held by another program. *(US-14)*
- [x] **4** `src/igor/transports/usb_serial.py`: pyserial (8N1, exclusive) + `pexpect.fdpexpect`; state discovery with at most two Enters; login without retry; prompt confirmed by a second Enter; EdgeOS output requested with `| no-more`; pager answered with one space; `exit` only from the op-mode prompt; port always closed. *(US-8 to US-12)*
- [x] **5** `server.run_show` dispatches `usb-serial`. *(US-11)*
- [x] **6** `devices.yaml` entry `er12`: EdgeRouter 12 on `/dev/ttyUSB0` at 115200, console only, no network. *(US-13)*
- [x] **7** Serial transport: send `exit` only from the op-mode prompt, with tests (the 12-01 spec review fix that the first implementation missed). *(serial-readonly US-4 AC-6)*

Changes from the design: the config-mode message is plain words without a dash, and the prompt is confirmed by pressing Enter once more, because a login banner can end a line in `#` or `>`.
