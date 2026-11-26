# switch_rename_prep.py

Prepares the configuration changes needed on neighbouring devices when one
or more Cisco switches are renamed. It finds every reference to the old
switch names on their CDP neighbours (interface descriptions, BGP neighbour descriptions,
VRF sections and anything else) and writes ready-to-review config with the
new name.

**It does not change any device.** It only runs `show cdp neighbors detail`
and `show running-config`. All output is written to local files for you to
review and apply yourself.

## Supported platforms

- Cisco NX-OS
- Cisco IOS / IOS-XE
- Cisco IOS-XR

The platform is identified from the CDP platform string. If it is not
recognised, Netmiko autodetect is used, falling back to IOS.

## Requirements

- Python 3.8 or later
- Netmiko 4 or later

```bash
pip install netmiko
```

- SSH access to the old switch and its neighbours from the machine running
  the script, using one username and password for all devices.

## How to run

```bash
python3 switch_rename_prep.py                 # asks for a file; Enter = one switch
python3 switch_rename_prep.py -f renames.csv  # many switches from a file
```

### One switch

Press Enter at the file prompt, then give:

| Prompt | Notes |
|---|---|
| Old switch name | Matching ignores case |
| New switch name | Written exactly as typed |
| Seed IP/hostname of the old switch | Defaults to the old name (needs DNS) |
| Username | Used for every device |
| Password | Hidden, not shown on screen |

### Many switches

Create a rename list, one switch per line:

```
# old_name, new_name, ip_or_hostname
CORE-SW01, DC1-CORE-01, 10.0.0.1
CORE-SW02, DC1-CORE-02, 10.0.0.2
CORE-SW03  DC1-CORE-03  core-sw03.corp.local
```

- Commas or spaces both work, so a CSV saved from Excel is fine.
- The third column is how to reach the old switch. If it is left out, the
  old name is used, which needs DNS.
- Blank lines, lines starting with `#`, and a header line starting `old`
  are ignored.
- The run stops before connecting to anything if a line is malformed or the
  same old name is listed twice. A line whose old and new names are the
  same is skipped.

Then give the file at the prompt or with `-f`, followed by the username and
password.

Example session:

```
Switch rename - neighbour config preparation (no changes applied)

Rename list file [Enter for a single switch]: renames.csv

2 rename(s):
  CORE-SW01                 -> DC1-CORE-01               via 10.0.0.1
  CORE-SW02                 -> DC1-CORE-02               via 10.0.0.2

Username        : netadmin
Password        :

Reading CDP neighbours ...
  CORE-SW01                 10.0.0.1         1 CDP neighbour(s)
  CORE-SW02                 10.0.0.2         2 CDP neighbour(s)

2 unique neighbour(s) to check (each connected to once, all old names searched)
  LEAF2                          192.168.0.12     ERROR: TCP connection to device failed.
  LEAF1                          192.168.0.11     cisco_nxos  OK=5 CHECK=1 REVIEW=0

6 instance(s) on 1 device(s). Output in ./renames_20261119_1349/
```

## What it does

1. Connects to each switch being renamed (the seeds) and reads its CDP
   neighbours.
2. Merges the neighbours into one list. A device next to several renamed
   switches is connected to only once.
3. Skips neighbours that are not routers or switches (phones, APs, hosts)
   and any with no IP address in CDP. The management address is used where
   CDP gives one.
4. Connects to up to 5 neighbours at a time and captures each running config.
5. Searches each config for **all** the old names in one pass, as whole
   names, ignoring case. So a device next to CORE-SW01 that also mentions
   CORE-SW02 gets both changes. Because it is one pass, swaps (A to B and B
   to A) come out correctly.
   - `CORE-SW01`, `core-sw01`, `to-CORE-SW01`, `CORE-SW01:Eth1/1` and
     `CORE-SW01.corp.local` all match.
   - `CORE-SW010` and `XCORE-SW01` do not match.
6. Records the full config hierarchy for each match, for example
   `router bgp 65001 > vrf PROD > neighbor 10.1.0.1`, so the change is
   applied in the correct place.
7. Sorts every match into one of three groups:

| Status | Meaning | Where it goes |
|---|---|---|
| OK | Name is in free text (`description`, `remark`) or a banner. Re-entering overwrites the old value. Banners are rebuilt in full (see below). | `apply.txt` |
| CHECK | Name is a command argument, e.g. `ip host CORE-SW01 10.0.0.1`. Re-entering may add a second entry, so the old line may need removing with `no`. | `review.txt` |
| REVIEW | Name is in a section header (route-map, prefix-list, VRF name). Renaming creates a new object, so references and the old section need manual handling. | `review.txt` |

### Banners

If the old name appears in a banner (`motd`, `login`, `exec` and so on), the
whole banner is rebuilt as one paste-ready block. Re-entering `banner <type>`
replaces the existing banner, so this is safe to apply.

- `banner motd ^CCC` means different things by platform, and both are
  handled:
  - IOS / IOS-XE / XR: `^C` is the delimiter, the banner ends at `^C`.
  - NX-OS: `^` is the delimiter, the banner ends at a bare `^`.
  The script tries the platform's own reading first, then the other.
- The delimiter is replaced with the first of `# % @ ~ | $ & *` not in the
  banner text, because a typed `^C` does not work as a delimiter when pasted.
- Characters after the delimiter on the first line (the `CC`/`CCC` in
  `^CCC`) are kept as banner text, as that is what the device holds. Delete
  that line from the new banner if you do not want it.
- If the end of a banner cannot be found within 60 lines, the banner is
  listed as REVIEW and the rest of the config is still checked normally.
- If the banner text contains every candidate delimiter, it is listed as
  REVIEW.

## Output

Each run creates a timestamped folder:

- One switch: `<old>_to_<new>_<YYYYMMDD_HHMM>/`
- Rename list: `<list file name>_<YYYYMMDD_HHMM>/`, for example
  `renames_20261119_1349/`

If you run it twice in the same minute, the second folder gets `_2` added.

All changes for all renames go into **one** set of files, with **one block
per device**. Each device's block holds every change it needs, for every
switch being renamed, so each device is updated in a single paste.

| File | Contents |
|---|---|
| `apply.txt` | OK changes for every device. Each device has a `!` comment header (name, IP, OS, which renames apply) followed by one `configure terminal` ... `end` block. IOS-XR blocks also include `commit`. |
| `rollback.txt` | The same blocks with the old names, to reverse `apply.txt`. |
| `review.txt` | CHECK and REVIEW items, grouped by device, each with section, current line, proposed line and a note. |
| `report.txt` | Plain-text report grouped by device. Each change shows the full current block and the full new block, ready to copy and paste. CHECK and REVIEW items include their note. |
| `report.csv` | Every instance found, plus any devices that could not be reached. One config line per row: each change is split across rows (parent lines, then the changed line) in the `current_config` and `new_config` columns, with a shared `change` number. A `renames` column shows which rename(s) each change is for. Select cells in Excel and copy to get paste-ready config. |
| `backups/<device>_running.cfg` | The running config captured from each neighbour. |

Example `apply.txt` (one device, two renames):

```
! ====================================================================
! LEAF1  (192.168.0.11, cisco_nxos)
! Renames: CORE-SW01 -> DC1-CORE-01, CORE-SW02 -> DC1-CORE-02
! ====================================================================
configure terminal
interface Ethernet1/49
  description to-DC1-CORE-01:Eth1/1
 exit
interface Ethernet1/50
  description to-DC1-CORE-02:Eth1/1
 exit
router bgp 65001
  neighbor 10.0.0.1
    description DC1-CORE-01
   exit
  neighbor 10.0.0.2
    description DC1-CORE-02
   exit
 exit
end
```

Copy from `configure terminal` to `end` for each device. The `!` header
lines are comments on IOS, NX-OS and XR, but leave them out of the paste if
you prefer.

Example `report.txt` entry:

```
[OK] line 2 - interface Ethernet1/49

--- Current ---
interface Ethernet1/49
  description to-core-sw01:Eth1/1

--- New ---
interface Ethernet1/49
  description to-DC1-CORE-01:Eth1/1
```

Example `report.csv` rows (columns ip, os and note omitted here):

| device | change | line | section | current_config | new_config | status |
|---|---|---|---|---|---|---|
| LEAF1 | 1 | 2 | interface Ethernet1/49 | interface Ethernet1/49 | interface Ethernet1/49 | OK |
| LEAF1 | 1 | 2 | interface Ethernet1/49 | &nbsp;&nbsp;description to-core-sw01:Eth1/1 | &nbsp;&nbsp;description to-DC1-CORE-01:Eth1/1 | OK |
| LEAF1 | 2 | 6 | router bgp 65001 > vrf PROD > neighbor 10.1.0.1 | router bgp 65001 | router bgp 65001 | OK |
| LEAF1 | 2 | 6 | router bgp 65001 > vrf PROD > neighbor 10.1.0.1 | &nbsp;&nbsp;vrf PROD | &nbsp;&nbsp;vrf PROD | OK |
| LEAF1 | 2 | 6 | router bgp 65001 > vrf PROD > neighbor 10.1.0.1 | &nbsp;&nbsp;&nbsp;&nbsp;neighbor 10.1.0.1 | &nbsp;&nbsp;&nbsp;&nbsp;neighbor 10.1.0.1 | OK |
| LEAF1 | 2 | 6 | router bgp 65001 > vrf PROD > neighbor 10.1.0.1 | &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;description CORE-SW01 PROD | &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;description DC1-CORE-01 PROD | OK |
| LEAF1 | 3 | 7 | (global) | ip host CORE-SW01 10.0.0.1 | ip host DC1-CORE-01 10.0.0.1 | CHECK |

The device, section and status repeat on every row, so filtering by device or
status keeps each block whole. The note is only on the first row of each
change.

## Applying the changes

1. Read `report.csv` and `review.txt`.
2. In a change window, apply `apply.txt` either by pasting each device's
   block, or with `push_apply.py` (below).
3. Handle CHECK and REVIEW items manually.
4. Keep `rollback.txt` ready in case you need to back out.

### push_apply.py

Pushes `apply.txt` (or `rollback.txt`) one device at a time, asking before
each one. **This script does change devices.**

```bash
python3 push_apply.py <output folder>/apply.txt
python3 push_apply.py <output folder>/rollback.txt   # to back out
```

It asks for the username and password once (password hidden), then for each
device:

1. Shows the full config block that will be sent.
2. Asks `Apply to <device>? [y]es / [n]o, skip / [q]uit` (Enter = skip).
3. Connects and checks the device's prompt matches the expected name. If it
   does not (for example the device was already renamed), it warns and asks
   again before sending anything.
4. Sends the block and checks the output for CLI errors (`% Invalid input`,
   `Incomplete command`, `Failed to commit` and so on). If any are found it
   shows them and does not offer to save.
5. If there were no errors, asks whether to save the config (`copy run start`).
   IOS-XR blocks are committed instead, which is already persistent.

At the end it prints a summary (applied / applied-with-errors / skipped /
failed / not done). Everything, including the full device output, is
written to `<file>_push_<YYYYMMDD_HHMM>.log` next to the input file.

You can edit `apply.txt` before pushing: delete a device's block to leave it
out, or change lines within it. Keep each device's `!` header lines
(the `! ====` separators and the `! NAME  (IP, OS)` line) as they are, since
the script uses them to split the file.

Notes:

- The device type comes from the header line, so it is not detected again.
- Blocks containing a banner are sent with Netmiko's command echo check
  turned off, because banner text does not echo like normal commands.
  Banner pushes have not been tested on live devices; check the first one.
- It does not re-check that the device's config still matches what was
  captured when `apply.txt` was generated. If the device may have changed
  since, re-run `switch_rename_prep.py` first.

## Pushing the changes: push_config.py

`push_config.py` pushes `apply.txt` (or `rollback.txt` to back out) one
device at a time, asking before each one.

```bash
python3 push_config.py renames_20261119_1349/apply.txt
python3 push_config.py renames_20261119_1349/rollback.txt   # back out
```

For each device it:

1. Shows the device name, IP, OS, which renames apply and the full config
   block.
2. Asks `[y]es / [n]o skip / [q]uit`. The default (Enter) is **skip**.
3. Connects and checks the device's prompt matches the expected name. If it
   does not (for example the IP now belongs to another box), it warns and
   asks again before doing anything.
4. Pushes the block and checks the output for CLI errors (`% Invalid
   input`, `% Incomplete command`, `ERROR:` and so on).
   - IOS / IOS-XE / NX-OS: changes go in line by line, so if there is an
     error, some lines may already be applied. It is reported so you can
     check, and use `rollback.txt` if needed.
   - IOS-XR: if there is an error, it sends `abort`, so nothing is
     committed. Otherwise it commits.
5. If it went in cleanly, asks whether to save (`write memory` /
   `copy run start`; default yes). Not asked on XR, where the commit is
   enough.

Every decision and all device output go to `push_log_<time>.txt` in the same
folder as the file pushed, and a summary is printed at the end:

```
Summary
  LEAF1                          applied + saved
  ACC1                           ERRORS - check
  PE1                            applied (committed)
  WRONG1                         skipped (wrong device?)
```

Only `apply.txt` / `rollback.txt` are pushed. CHECK and REVIEW items in
`review.txt` are never pushed.

Not yet tested on live devices; try it on one lab or low-risk device first.
In particular, blocks with a banner are sent with Netmiko's echo check off
(banner text is not echoed like normal commands), so check those devices'
output closely.

## Security

- The password is never shown or written to disk.
- The `backups/` folder and the output files contain device configuration
  and may include secrets (SNMP communities, keys, password hashes). Store
  them according to your security policy and do not commit them to Git.
  Add this to the repository's `.gitignore` (it matches the timestamped
  output folders; check it does not also match a folder you want to keep):

  ```
  *_????????_????*/
  ```

## Limitations

- Only direct CDP neighbours of the switches being renamed are checked, but
  each one is searched for every old name in the list. The renamed switches'
  own `hostname` lines are not changed.
- If a seed cannot be reached, its neighbours are not checked (unless they
  are also next to another seed). It is listed as ERROR in `report.csv`.
- Hyphens count as separators, so an old name of `SW01` also matches
  `SW01-B`. Check `report.csv` if you have names like that.
- Devices are reached on the IP address CDP advertises. If that address is
  not reachable from where the script runs (for example it sits in a VRF
  your host cannot reach), the device is listed as ERROR in `report.csv`
  and the run continues.
- The `exit` lines in IOS-XR apply files have not been tested on a live XR
  device. Check one before using them widely.

## Settings

These can be changed at the top of the script:

| Setting | Default | Purpose |
|---|---|---|
| `MAX_WORKERS` | 5 | Number of devices connected to at once |
| `CDP_CAPS_INCLUDE` | Router, Switch | CDP capabilities that are checked |
| `READ_TIMEOUT` | 120 | Seconds allowed for `show running-config` |
