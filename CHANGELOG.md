# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic
Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [1.2.6] - 2027-01-02

Requires `walkingpad-controller` 1.2.4.

### Fixed

- **Other commands no longer wait after the belt switch (manual mode) was
  turned off at rest** (KingSmith pads with FTMS). The pad is still watched for
  about 8 seconds, in case it is in the start countdown. A start, speed change
  or stop from Home Assistant is now sent right away in that time. A start with the
  remote in the first seconds can't be told from a countdown that was already
  running, so the belt is still paused then; press start again.

## [1.2.5] - 2027-01-01

Requires `walkingpad-controller` 1.2.3.

### Fixed

- **The WalkingPad Z3 (`KS-AP-ZF3`, `KS-Z3F`) can be controlled.** It showed
  data but ignored start, speed and stop.
- **Switching the belt off during the 3-2-1 countdown works** (KingSmith pads
  with FTMS). The pad rejects the command then, and the belt kept running. Now
  it is paused as soon as it moves. On a pad that is already at rest, switching
  off can therefore take about 8 seconds, and other commands wait for it.
- Status messages without a speed are no longer read as 0 km/h.

- **The entities show a new connection right away.** They used to wait for the
  next status update. A pad that was unlocked while connecting (KS-Z3F) sends
  none until the belt moves, so it looked disconnected although it could be
  controlled.

## [1.2.4] - 2026-12-22

### Fixed

- **More treadmills are discovered automatically.** Added the Bluetooth names
  `KS-BDC*` (Korean WalkingPad C2 / WPS1F, `KS-BDC2`), `KS-SMC21C-*` and
  `ZP-ZEALR1-*` (MC-21 variants the library already knew). Until now they had
  to be set up manually. Fixes #37.

## [1.2.3] - 2026-12-15

Requires `walkingpad-controller` 1.2.2.

### Changed

- The integration's "Enable debug logging" toggle now also covers the
  `walkingpad_controller` library.

### Fixed

- **FTMS treadmills misdetected as Sperax.** Some FTMS pads (e.g. the Z3
  Hybrid, `KS-AP-ZQ3`) also offer the Sperax service `0xFFF0`. Once detected
  as `sperax` (likely from an incomplete service table right after power-on),
  they stayed on Sperax for good: the treadmill connected, but belt and speed
  commands did nothing. With the matching `walkingpad-controller` fix, a
  stored `sperax` on such a device is detected again and replaced by `ftms`
  (the entities follow automatically), and a known FTMS protocol is never
  switched to Sperax. Fixes #32.

## [1.2.2] - 2026-12-11

Requires `walkingpad-controller` 1.2.1.

### Added

- **Early A1 (WPA1F, 2019): telemetry only.** The library recognizes it by its
  GATT layout and only reads its status. Belt, speed, stop and sound controls
  are not offered for it, even with remote control enabled. Discovered under
  the name `Walkingpad`, tested on a physical WPA1F. Thanks to @toper777.

### Changed

- The `walkingpad-controller` requirement now has an upper bound (`<2`).
- **No extra probe connection after a restart.** The protocol of the last
  successful connection is stored in the config entry and handed to the
  library, so a WiLink treadmill (whose name doesn't tell the protocol) is
  connected once instead of probed first. The name still wins, and if the
  stored protocol doesn't match the device any more it is detected again and
  updated. With `walkingpad-controller` 1.2.0 the
  device is probed as before.
- WiLink treadmills are connected through bleak-retry-connector like FTMS and
  Sperax ones (retries with backoff, connection-slot handling) instead of one
  bare 10-second connect attempt, which recent Home Assistant versions also
  warn about. (Library change, 1.2.1.)

### Fixed

- **A treadmill that isn't reachable yet after a restart is no longer logged
  as an error with a traceback** ("Unable to connect to WalkingPad"). It is a
  warning with the Bluetooth reason, like any other failed connection
  attempt. A reachable device that speaks no supported protocol is still
  logged as an error, once, without a traceback. (Needs
  `walkingpad-controller` 1.2.1.)
- Connection timeouts are logged with their type instead of an empty message
  ("Unable to connect to WalkingPad: TimeoutError").
- **Remote control enabled and quickly disabled again** could leave the
  controls visible although the saved option was off (and vice versa). The
  controls now always end up matching the latest options.
- **Belt commands now honour the remote-control option when they are
  sent**, not only when the controls are created: with the option off, start,
  speed, incline, vibration and mode changes are refused (stop and pause
  still work), also from controls a failed reload may have left behind and
  for a command that was waiting for the connection when the option went
  off. A command already handed to the library is not cancelled: with
  `walkingpad-controller` 1.2.0 an FTMS start may wait for the belt to stand
  still, and a speed change for it to spin up, before it is sent; turning the
  option off during that wait doesn't stop it. Stop and pause always work. A
  platform whose reload fails keeps or lacks its entities until the
  integration is reloaded.
- **Protocol-specific entities appear without a restart.** If the first
  connection finds another protocol than the controls and sensors were set
  up with (a new entry for a treadmill detected only by probing, e.g. the
  FTMS-speaking Sperax RM-01, or a stale stored protocol), the affected
  platforms are reloaded once; the connection stays. Until a connection
  confirms it, the entities follow the stored protocol, also with
  `walkingpad-controller` 1.2.0. Only a successful connection counts: an
  options change while the library is still trying another protocol no
  longer sets the entities up for that protocol.
- A stop or pause that waits for a connection attempt still in progress now
  says "still connecting" instead of "not reachable"; the attempt may still
  succeed.

## [1.2.1] - 2026-11-24

Requires `walkingpad-controller` 1.1.1.

### Fixed

- **Stop and pause no longer wait for a sound change in progress**, and they
  drop a start or speed change that was not sent yet.
- A session stopped from pause is shown as stopped, with its counters reset,
  also after the sound was switched.
- The Sound switch recovers if the treadmill locks the channel again, and
  shows the new state once the treadmill acknowledged it.
- Changing the idle-disconnect minutes applies at once, without reloading the
  controls.

## [1.2.0] - 2026-11-24

Requires `walkingpad-controller` 1.1.0.

### Added

- **Sound** switch for KS-HD-* treadmills (tested on the KS-Z1D): turns the
  buzzer on or off, like the setting in the KS Fit app.

## [1.1.1] - 2026-11-24

### Fixed

- The first idle disconnect is no longer delayed on a host that has just
  booted.

## [1.1.0] - 2026-11-24

### Added

- Option **Disconnect when idle**: releases the connection after the belt has
  stood still for the configured minutes, so the KS-Z1D no longer beeps every
  10 minutes. Off by default.

## [1.0.0] - 2026-11-22

First stable release. Requires `walkingpad-controller` 1.0.0.

### Highlights

- **The treadmill's remote control works while Home Assistant is
  connected through an ESPHome Bluetooth proxy** (since 0.6.2).
- **Stop and pause take priority** over a pending start or speed change.

### Fixed

- A paused session is shown as paused right after (re)connecting, not as
  stopped.

## [0.6.2] - 2026-11-22

### Fixed

- **The treadmill's own remote control works while Home Assistant is
  connected through an ESPHome Bluetooth proxy.** The proxies keep the link
  at a ~10 ms connection interval, at which the KS-Z1D ignores its remote;
  `walkingpad-controller` 0.6.2 asks the proxy for 30-50 ms after
  connecting. Requires a proxy firmware that supports setting connection
  parameters (current ESPHome); older firmware ignores the request.

## [0.6.1] - 2026-11-22

Tested on a KingSmith KS-Z1D through an ESPHome Bluetooth proxy.

### Changed

- Requires `walkingpad-controller` 0.6.1: Stop and pause take priority over
  a pending start or speed change; a start or speed change right after Stop
  waits until the belt has run down (it was lost on the KS-Z1D); the state
  is right after a stop from pause and after a pause right after a
  reconnect; control is requested again after a reset.
- **Stop button works while disconnected.** With Stay Connected off the link
  is released 5 s after each command, even while the belt runs; the Stop
  button was then greyed out. It now connects first, waits for a reconnect
  already in progress instead of dropping the press, and shows an error if
  the stop could not be sent or was not confirmed. Pausing via the belt
  switch reports failures the same way.
- **Protocol detection by the advertised name.** If the name entered at
  setup doesn't match a known prefix, the integration remembers the name
  the treadmill advertises once Home Assistant has seen it, and always
  connects through the BLE device from the latest advertisement.
- Learning that name, or any other entry-data update, no longer reloads the
  belt switch, speed slider and buttons; only real option changes do.

### Fixed

- Deprecated `device_registry.async_get_device` (stops working in HA
  2027.8) replaced by the entry-scoped lookup, with a fallback for older
  cores.
- Unloading the entry no longer restarts the reconnect loop, accepts new
  commands, or leaves a connect that was in flight connected.
- A stale idle-disconnect timer no longer cuts the link right after a new
  command.
- README: the belt switch pauses (Stop ends the session); removed the claim
  of an automatic speed recovery after a reconnect.

## [0.6.1b1] - 2026-11-21 (beta)

### Changed

- Requires `walkingpad-controller` 0.6.1b1 (beta): sturdier FTMS command
  acknowledgements and reconnects, R3 stop handling also with nameless BT
  proxy devices and telemetry resubscribe, `set_speed(0)` pauses instead
  of starting, several Sperax and WiLink fixes.

- Internal cleanup without behaviour changes: shared entity helpers
  (`entity.py`), one code path for all BLE commands, config-flow option
  helper, removed dead code, corrected comments, ruff-clean.

## [0.6.0] - 2026-11-21

### Added

- **KingSmith R3 discovery.** Pads advertising as `KS-AP-*` (e.g. the R3,
  `KS-AP-RQ3`) are now discovered via Bluetooth and handled as FTMS. Thanks
  @pookey (#6).

### Changed

- Bumps `walkingpad-controller` to 0.6.0. On the R3, "Stop Session" now
  pauses the belt and waits for confirmed standstill before ending the
  session, because the R3 rejects FTMS STOP while the belt moves. FTMS
  commands are also serialised, so a speed change sent while the belt is
  starting waits for the start to finish.

## [0.5.1] - 2026-08-16

### Fixed

- **Sperax name detection no longer misroutes FTMS pads.** Bumps
  `walkingpad-controller` to 0.5.1, which limits the Sperax vendor-protocol
  name match to the P3 Max (`SPERAX_P3MAX`) instead of any `SPERAX_` name.
  Sperax-branded pads that speak FTMS (e.g. the RM-01) are handled as FTMS
  again instead of being pushed onto the wrong protocol.

### Changed

- README updated for the v0.5.0 features (Sperax P3 Max support, Reconnect
  button, incline/vibration controls, unit-aware speed slider) and corrected
  where it was stale (Stay Connected is always created; no auto-toggle).

## [0.5.0] - 2026-08-16

### Added

- **Sperax P3 Max (wi-linktech WLT6200) support.** Adds a second protocol
  alongside FTMS/WiLink: connect, speed control (up to 12 km/h), start /
  stop / pause, incline (0-10), and vibration control, plus decoding of the
  device's status frames (speed, distance, duration, steps, incline,
  vibration). Incline and vibration controls and read-only sensors appear
  only on Sperax devices. Requires `walkingpad-controller` 0.5.0.
- **Reconnect button.** A manual "Reconnect" button forces an immediate
  BLE reconnect attempt instead of waiting out the reconnect loop's
  backoff (which settles at 30 s between tries once the treadmill has
  been off for a while). Pressing it cancels the in-flight backoff sleep,
  connects right away, and — if that fails and Stay-connected is on —
  re-arms the loop so it keeps retrying. Enabled only while disconnected;
  greys out once connected. Lives under Konfiguration / Diagnostics next
  to the Connected sensor. Resolves #4.
- **Speed slider unit conversion.** The speed adjustment now carries the
  SPEED device class, so Home Assistant displays it in the user's preferred
  unit (e.g. mph) and converts the set value back to km/h before sending it
  to the belt — matching the "Current speed" sensor. Note the whole scale is
  converted, so the 0.5 km/h step lands on non-round mph values. Resolves #5.

## [0.4.16] - 2026-05-10

### Changed

- Bumps `walkingpad-controller` to **0.4.11**, which switches the FTMS
  connect path to `bleak_retry_connector.establish_connection()`.
  Addresses the long-standing `BleakClient.connect() called without
  bleak-retry-connector` warning and substantially improves connection
  reliability on ESPHome BT-proxy setups (no more
  `ESP_GATT_CONN_FAIL_ESTABLISH` floods on marginal RSSI).

## [0.4.15] - 2026-05-10

### Fixed

- **Stop button now lives under Steuerelemente / Controls.** It was
  previously categorised as a diagnostic/config entity, so it ended up
  buried under Konfiguration on the device card. The Stop button is a
  primary user-facing control and belongs alongside the belt switch
  and speed slider.

## [0.4.14] - 2026-05-10

### Fixed

- **Reconnect task and BLE callbacks no longer leak across integration
  reloads.** `async_unload_entry` now calls
  `coordinator.async_shutdown()` before clearing `hass.data` — without
  this, each reload added another listener and the duplicate-event
  firing we eliminated in 0.4.10 came back.
- **Reconnect-task drain on disconnect.** Cancelling the reconnect
  loop and immediately running the disconnect raced against the
  in-flight `walkingpad.connect()`, both touching
  `_connection_status`. The cancel now also awaits the loop so the
  state is settled before disconnect runs.
- **Firmware version now appears on the device card.** Entities
  snapshot `firmware_version` into their `DeviceInfo` at construction
  time, but the library only reads it on connect, so the card stayed
  empty. The coordinator now pushes the value into the device
  registry on the first status update where it's known.
- **Defensive entity-id migration (issue #2).** A failed migration
  (e.g. an orphan from a previous registration occupying the canonical
  entity_id) no longer kills integration setup; it logs a warning and
  the integration loads.
- **Stop button** entity's coordinator-update handler is now
  `@callback`-decorated, matching the other entities and silencing
  HA's thread-safety warnings.
- Drop deprecated `CONNECTION_CLASS` from the config flow.

### Changed

- Bumps `walkingpad-controller` to **0.4.10**, which brings:
  - WiLink: surface unilateral disconnects to upper layers (legacy
    devices' disconnect callback never fired before).
  - `WalkingPadController.disconnect()` no longer skips teardown when
    the cached `_connected` bit drifted from the live backend state.

## [0.4.13] - 2026-05-10

### Added

- **`paused` state on the `walkingpad_state` sensor.** When the user
  toggles the belt off (which now sends FTMS PAUSE — see 0.4.12), the
  state sensor reports `paused` instead of `stopped`, so dashboards
  and automations can distinguish "session paused, will resume" from
  "session ended, counters reset on next start". Pulls in
  [walkingpad-controller 0.4.8](https://github.com/mcdax/walkingpad-controller/releases/tag/v0.4.8)
  which adds `BeltState.PAUSED` and tracks it from FTMS Status events.
- **Stop button entity** (`button.walkingpad_stop_session`) that sends
  the hard-stop variant — full session end with counters reset. Useful
  when you actually want to start over instead of resume. Available
  only when the BLE link is up; gated by remote-control like the belt
  switch. Refs [walkingpad-controller#2](https://github.com/mcdax/walkingpad-controller/issues/2).

## [0.4.12] - 2026-05-10

### Changed

- **Belt toggle now pauses instead of fully stopping.** Previously
  toggling the belt switch off ended the session and zeroed the
  counters; toggling on then started a fresh session. This didn't
  match what the phone app and the physical remote do, where pressing
  stop pauses the session and counters carry over to the next start.
  The toggle now sends FTMS PAUSE (`STOP_OR_PAUSE` opcode `0x08` with
  PAUSE param `0x02`), via the new `WalkingPadController.pause()`
  exposed in `walkingpad-controller` 0.4.7. The hard-stop path
  (`stop_belt()`) is still available on the WalkingPad wrapper for
  explicit session resets.
  Refs [walkingpad-controller#2](https://github.com/mcdax/walkingpad-controller/issues/2).

## [0.4.11] - 2026-05-05

### Fixed

- Connection stability on marginal-signal hardware. Pulls in
  `walkingpad-controller` 0.4.6, which removes the Training Status
  CCCD subscription from the connect critical path. Measured impact
  on KS-HD-Z1D at -83 dBm RSSI: 20-second idle survival rate went
  from 0/5 to 4/5. See
  [walkingpad-controller v0.4.6](https://github.com/mcdax/walkingpad-controller/releases/tag/v0.4.6)
  for the bisection that motivated the change.

### Removed

- The `walkingpad_training_status` sensor was removed because the
  underlying Training Status (0x2AD3) subscription is no longer made
  on connect (see above). Existing installations may see the entity
  as "unavailable" — it can be deleted from the entity registry.
  The field is still passed through coord data so a future opt-in
  re-subscribe could revive the sensor without further coord changes.

## [0.4.10] - 2026-05-05

### Fixed

- **Belt toggle now starts the belt directly from a disconnected state.**
  Previously the toggle went unavailable when the BLE link was down,
  forcing the user to first re-enable Stay-connected (or use the speed
  slider) before they could start a walk. The toggle now stays
  available; tapping it triggers the same connect-and-issue sequence
  the slider already used.
- **Auto-reconnect on BLE drops with backoff.** KingSmith firmware
  occasionally drops the link mid-command (e.g. during a cold-start
  `START_OR_RESUME`) and then refuses new connections for tens of
  seconds. The previous single +1 s reconnect attempt was getting
  overrun by the library's own internal retry and never fired again,
  leaving the integration stuck for minutes until the next polling tick
  recovered. The disconnect callback now schedules attempts at +3 s,
  +10 s, +30 s, and +60 s, covering the firmware's full recovery
  window.
- **Stay-connected truly keeps the link alive.** When Stay-connected
  was ON and the user navigated to a different HA page, the coordinator
  was disconnecting the BLE link as soon as listeners dropped to zero
  (the `_unschedule_refresh` handler unconditionally tore down the
  link). Returning to the device page would then show stale "unavailable"
  state until reconnect kicked in. The disconnect on listener-drop is
  now skipped when Stay-connected is ON.

## [0.4.9] - 2026-05-05

### Fixed

- **Belt switch lagged behind state changes.** After dragging the
  speed slider, "Zustand" updated promptly but the **Belt** toggle
  stayed in the wrong position for tens of seconds before flipping.
  Cause: the belt-switch entity wasn't subscribed to coordinator
  updates and was relying on HA's default polling. It now subscribes
  to coordinator notifications (the same mechanism the **Zustand**
  and **Verbunden** entities already used) and re-evaluates `is_on`
  immediately on every status update.

## [0.4.8] - 2026-05-05

### Fixed

- **Speed slider now works while disconnected.** With Stay-connected
  off and the belt stopped, dragging the slider previously did nothing
  — HA gated the service call on the entity's "available" flag, which
  was tied to the BLE link. The slider now stays available, the
  underlying library connects-and-issues, and the belt starts at the
  requested speed. (Bug #9 in the audit.)
- **Belt switch entity_id is no longer mode-locked.** Earlier, the
  manual-mode and auto-mode switch classes shared one `unique_id` but
  used different `translation_key`s, so the entity_id froze to
  whichever class was first registered. Both variants now use the
  unified `walkingpad_belt` translation_key; existing installs are
  migrated. (Bug #2.)
- **Belt switch goes unavailable when disconnected.** Matches the
  sensor behavior; previously the switch silently no-op'd if you
  tapped it while the link was down. (Bug #11.)
- **Stale 2ADA event on every reconnect.** Fixed in
  walkingpad-controller 0.4.5 — KingSmith firmware replays its
  current Fitness Machine Status when the CCCD is enabled, which
  flipped `last_fm_event` to a misleading historical value within a
  second of every connect. The first 2ADA event after subscribe is
  now skipped. (Bug #5.)

### Changed

- **Canonical English entity_ids on every install.** New entities now
  pin their entity_id to a stable English slug derived from the
  unique_id key, rather than letting HA derive it from the localized
  friendly_name. Existing installs are migrated on integration
  reload — entities like `sensor.state`, `switch.stay_connected`,
  `number.speed`, and `sensor.walkingpad_kalorienrate` are renamed to
  `sensor.walkingpad_state`, `switch.walkingpad_stay_connected`,
  `number.walkingpad_speed`, `sensor.walkingpad_calories_per_hour`,
  and so on.

  **Action required:** any automations, scripts, or dashboards
  referencing the old entity_ids need to be updated. The migration
  log will list each rename in the HA logs at integration reload, so
  you can grep for "Migrating entity_id" to see exactly what changed.
- **Enum sensor states are now translated.** `Mode`, `State`,
  `Training status`, `Last FTMS event`, and `Protocol` sensors now
  show user-readable values in the UI's locale (English/German)
  instead of raw snake_case identifiers. (Bug #4 / #8.)
- Bumps `walkingpad-controller` to **0.4.5**.

### Known limitations

- On KS-HD-Z1D (and likely other KS-HD-* models), the `Last FTMS
  event` sensor only captures **start** and **stop** events. The
  device's firmware does not emit `target_speed_changed` 2ADA events
  when speed is changed via the Control Point — the new speed shows
  up only via the live `Treadmill Data` notifications, which drive
  `Current speed` directly. (Bug #6.)
- Rapid switch toggles within roughly one second (e.g. tapping the
  Belt switch off+on in quick succession) may lose the second
  command. Wait for the device to reach the first state before
  issuing the next. (Bug #10 — work in progress.)

## [0.4.7] - 2026-05-05

### Added

- **Connected** binary sensor (`binary_sensor.walkingpad_connected`,
  `device_class=connectivity`, diagnostic) showing whether HA currently
  has an active BLE link to the treadmill.
- **Calorie rate** sensor (kcal/h, FTMS only).
- **Heart rate** sensor (bpm, FTMS only). Reports as unavailable when
  no HR strap is paired with the treadmill — FTMS reports `0` in that
  case, which would otherwise mislead.
- **Protocol** sensor (enum: `ftms` / `wilink` / `unknown`, diagnostic).
- **Min speed**, **Max speed**, **Speed increment** sensors (km/h,
  diagnostic) — exposes the device-capability values that already drive
  the speed slider, so they're available for use in templates and
  automations.
- **Firmware version** sensor (string, FTMS-only, diagnostic) —
  populated from the FTMS Software Revision String. Also continues to
  appear as `sw_version` on the device card.

### Fixed

- The library's BLE-disconnect callback was previously not propagated
  to the coordinator, meaning entities (sensor `available`, switches
  `is_on`, the new connected binary sensor) didn't react to mid-session
  link drops promptly. The disconnect now flows through to all
  registered listeners.

### Changed

- Internal: `WalkingPadSensorEntityDescription.value_fn` now receives
  the coordinator instead of the bare status dict, so static device-
  info sensors and dynamic status sensors share the same description
  class. New `static=True` flag marks sensors whose value comes from
  device capabilities and stays available even with BLE down.

## [0.4.6] - 2026-05-05

### Changed

- When **Stay connected** is OFF, the BLE link is now held for **5 seconds
  after the last action** before being dropped, instead of disconnecting
  immediately after every command. This prevents connect/disconnect churn
  when issuing a burst of actions in quick succession (e.g. start belt
  then set speed, or set speed multiple times). Each new action resets
  the 5 s timer; the link is dropped once the timer expires with no new
  activity.

## [0.4.5] - 2026-05-05

### Changed

- The **Stay connected** toggle is now strictly user-controlled. Pressing
  the **Belt** switch (in either Manual or Auto mode) no longer flips
  Stay-connected on or off as a side effect; whatever value the user has
  set is preserved across belt start/stop. Removes the deferred-disconnect
  plumbing that was used to "borrow and return" the toggle for the
  duration of a walk.

  If you have Stay-connected **off** and you start the belt, the library
  will connect just long enough to send the start command and disconnect
  immediately afterwards — the belt keeps running, but live sensors stay
  stale until you re-enable Stay-connected.

## [0.4.4] - 2026-05-04

### Added

- Two new diagnostic sensors on FTMS devices, populated from the Training
  Status (`0x2AD3`) and Fitness Machine Status (`0x2ADA`) notifications
  the library subscribes to:
  - **Training status** — Bluetooth SIG FTMS standard enum: `idle`,
    `warming_up`, `low_intensity_interval`, `high_intensity_interval`,
    `recovery_interval`, `cool_down`, `manual_mode`, `pre_workout`,
    `post_workout`, etc.
  - **Last FTMS event** — opcode of the most recent state-change event:
    `started_or_resumed`, `stopped_or_paused`, `target_speed_changed`,
    `target_inclination_changed`, etc.

### Changed

- Bumps `walkingpad-controller` to **0.4.4**, which extends
  `TreadmillStatus` with `training_status` and `last_fm_event` fields
  and fires the status callback whenever they change.

## [0.4.3] - 2026-05-04

### Added

- device card now shows the **firmware version** (read from FTMS Software
  Revision String 0x2A28) and the BLE-advertised model name. Powered by
  the new properties in `walkingpad-controller` 0.4.3.

### Changed

- bumps `walkingpad-controller` to **0.4.3**, which (a) adds eager FTMS
  detection for the MC-21 family (`KS-MC21-*`, `KS-SMC21C-*`,
  `ZP-ZEALR1-*`), (b) staggers the FTMS CCCD subscriptions to match KS
  Fit's connect timing, (c) acknowledges Control Point commands via
  Fitness Machine Status events on the vendor pre-amble path, and
  (d) subscribes to Training Status (`0x2AD3`).

## [0.4.2] - 2026-05-04

### Fixed

- pressing the belt **Stop** switch no longer drops the BLE connection
  and silently flips the **Stay connected** toggle off when the user
  has opted in to a persistent connection. The deferred-disconnect now
  only fires when the belt switch had to flip `stay_connected` on for
  the duration of the walk (i.e. it was off beforehand).

## [0.4.1] - 2026-05-04

### Fixed

- speed control on KingSmith MC-21 (and other models exposing the
  vendor pre-amble characteristic) — bumps `walkingpad-controller`
  to 0.4.1, which writes the required pre-amble before each FTMS
  Control Point command and tolerates `REQUEST_CONTROL` rejection.
  See [walkingpad-controller#1](https://github.com/mcdax/walkingpad-controller/issues/1).

## [0.3.0] - 2025-11-15

### Added

- remote control configuration options
- new sensors (walkingpad_state and walkingpad_mode)
- belt control switch
- speed control

## [0.2.1] - 2025-08-08

### Changed

- upgrade homeassistant to 2025.8.0
- upgrade ph4-walkingpad to 1.0.2

### Fixed

- error when using this integration with latest versions of bleak

## [0.2.0] - 2025-02-23

### Changed

- add support for more WalkingPad models
- upgrade homeassistant to 2025.2.5

### Fixed

- warnings about invalid suggested_unit_of_measurement
- add missing translations for sensor names
- handle unknown belt states

## [0.1.0] - 2024-03-29

### Added

- support for WalkingPad A1 Pro
- manual config flow
- bluetooth discovery config flow
- distance sensor
- steps sensor
- duration sensors (available in several units : minutes, hours, days)
- current speed sensor
- basic configuration guide in the README

[unreleased]: https://github.com/madmatah/compare/v0.3.0...main
[0.3.0]: https://github.com/madmatah/compare/v0.2.1...v0.3.0
[0.2.1]: https://github.com/madmatah/compare/v0.2.0...v0.2.1
[0.2.0]: https://github.com/madmatah/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/madmatah/hass-walkingpad/compare/eb2749688ebbf334fa29c5004511e8ee8680307f...v0.1.0
