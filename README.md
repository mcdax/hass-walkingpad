# Walkingpad - Home Assistant custom integration

[![GitHub Release][releases-shield]][releases]
[![GitHub Activity][commits-shield]][commits]
[![License][license-shield]](LICENSE)

Home Assistant custom integration for KingSmith WalkingPad treadmills. Supports the standard **FTMS** (Fitness Machine Service) BLE protocol, the legacy **WiLink** protocol, and the **Sperax** (wi-linktech WLT6200) protocol used by the Sperax P3 Max.

> This is a fork of [madmatah/hass-walkingpad](https://github.com/madmatah/hass-walkingpad) that adds FTMS and Sperax protocol support via the [walkingpad-controller](https://github.com/mcdax/walkingpad-controller) library.

**This integration will set up the following platforms.**

Platform | Description
-- | --
`sensor` | WalkingPad usage metrics (speed, distance, duration, steps, calories, and — on Sperax devices — incline and vibration level).
`binary_sensor` | Connection status.
`switch` | Stay-connected toggle (always available), plus belt control when remote control is enabled.
`number` | Speed control in manual mode, plus incline and vibration on Sperax devices (require remote control to be enabled).
`button` | Reconnect (always available), plus a Stop-session button when remote control is enabled.

## Installation

### HACS
1. Open the HACS dashboard then click `Integrations`,
1. Click the `3 dots menu` on the top right corner
1. Click `Custom repository`
1. Enter the repo url `https://github.com/mcdax/hass-walkingpad`
1. Chose a the `Integration` category then **Submit**
1. Click on the new `Kingsmith WalkingPad` repo
1. Click on `Download` on the bottom right corner.
1. Restart Home Assistant

### Manual
1. Using the tool of choice open the directory (folder) for your HA configuration (where you find `configuration.yaml`).
1. If you do not have a `custom_components` directory (folder) there, you need to create it.
1. In the `custom_components` directory (folder) create a new folder called `king_smith`.
1. Download _all_ the files from the `custom_components/king_smith/` directory (folder) in this repository.
1. Place the files you downloaded in the new directory (folder) you created.
1. Restart Home Assistant
1. In the HA UI go to "Configuration" -> "Integrations" click "+" and search for "WalkingPad"

## Configuration

To add your WalkingPad device to Home assistant, you must have a bluetooth adapter configured or a bluetooth proxy. This part is documented in the [Bluetooth](https://www.home-assistant.io/integrations/bluetooth/) page of the official Home Assistant documentation.

Before all, ensure that your WalkingPad device is not connected to any device, or it will not be detected.

This custom integration offers 2 configuration modes :

### 1. Automatic bluetooth discovery

Your WalkingPad can be detected automatically by HomeAssistant if its name is recognized by this integration.

In this case, you will see a new discovered device in `Settings > Devices & Services`.

![Disvocered device](./assets/images/discovered-device.png)

Just click and configure and enter a friendly name for your device:

![Automatic config flow](./assets/images/bluetooth-config-flow.png)
That's it!

If your device is not detected, read the [FAQ](#my-walkingpad-device-is-not-detected) and try to use the Manual configuration mode.

### 2. Manual configuration

In `Settings > Devices & Services`, click on `Add integration` and look for `KingSmith WalkingPad` brand.

If you click on it, it will open the manual configuration form:

![Manual configuration](./assets/images/manual-config-flow.png)
Enter your device MAC address in the "device" field and a friendly name in the "name" field.

See the [FAQ](#my-walkingpad-device-is-not-detected) for more details.

### 3. Remote control

This integration supports remote control of your WalkingPad device, allowing you to start/stop the belt and adjust speed directly from Home Assistant. However, **remote control is disabled by default** for safety reasons, as it can create dangerous situations.

To enable remote control, you can either:
- Activate it during the initial setup (automatic or manual configuration) by expanding the "Remote control" section in the configuration form
- Enable it later by going to `Settings > Devices & Services`, selecting your WalkingPad integration, clicking on the three dots menu, and choosing "Configure"

Once enabled, you need to select a preferred mode that determines how the remote control behaves:

#### Manual mode (default)

When manual mode is selected:
- A **switch entity** is created that directly controls the belt. Turning the switch on starts (or resumes) the belt, turning it off **pauses** it and keeps the session counters. Use the Stop button to end the session.
- A **number entity** is created for speed control. The available range and step are read from the device at connection time (for example up to 12 km/h on the Sperax P3 Max), and the slider follows your Home Assistant unit setting (so it can display mph and convert back to km/h for the belt). On FTMS and Sperax devices you can set a speed even while stopped or disconnected — the integration connects and starts the belt as needed. On legacy WiLink devices the speed can only be adjusted while the belt is active or starting.

#### Auto mode

When auto mode is selected:
- A **switch entity** is created that controls the WalkingPad mode switching. Turning the switch on switches the device to AUTO mode (the belt will start automatically when motion is detected), turning it off switches it to STANDBY mode.
- No speed control is available in auto mode, as the WalkingPad automatically adjusts the speed based on detected motion.

**Important safety note**: Always ensure the WalkingPad area is clear before using remote control features. Use these features at your own risk.

### 4. Stay Connected switch

A **Stay Connected** switch entity is always created (independently of remote control). It controls whether the BLE connection to the treadmill is kept open:

- **ON** (connected): The integration maintains a BLE connection for real-time sensor updates. Required for remote control commands.
- **OFF** (disconnected): The BLE connection is released. Sensors show stale data. Other Bluetooth clients (e.g. KS Fit app) can connect.

Stay Connected stays under your control — the integration does not flip it automatically when you start or stop the belt. With it off, belt and speed commands still work: the integration briefly connects to send the command, then releases the link again 5 seconds after the last command — **even while the belt is running**, so the sensors stop updating during the walk. The belt switch, the speed slider and the Stop button stay usable and connect first when needed.

**Disconnect when idle** (integration options, default 0 = never): releases the connection after the belt has stood still for that many minutes, even with Stay Connected on. The KS-Z1D resets itself and beeps every 10 minutes while it stands still with a Bluetooth connection, but not without one; 5 minutes avoids that. A command, the Reconnect button or switching Stay Connected off and on connects again. While disconnected, Home Assistant does not notice a start from the remote.

**Sound** switch (KS-HD-* treadmills): turns the treadmill's buzzer on or off, as in the KS Fit app; the treadmill remembers it. Changes made in the app are not noticed. After switching, the treadmill sends no data while standing still until the next reconnect.

### 5. Buttons

- **Reconnect** (always available): forces an immediate BLE reconnect instead of waiting out the automatic retry backoff, which can take up to 30 seconds once the treadmill has been off for a while. It is only enabled while the device is disconnected and lives under Konfiguration / Diagnostics.
- **Stop** (when remote control is enabled): ends the current session and resets the counters. Different from the belt switch, which pauses and keeps the counters. It is usable while disconnected too (it connects first, and waits for a reconnect that is already in progress). If the stop cannot be sent or the treadmill does not confirm it, Home Assistant shows an error — it is not a replacement for the treadmill's own stop button or safety key.

### 6. Incline and vibration (Sperax P3 Max)

On Sperax devices, two extra **number entities** are created when remote control is enabled: incline (0–10) and vibration (0 = off, 1–4). Matching read-only sensors show the current incline and vibration level. On the P3 Max the belt and the vibration motor are mutually exclusive — turning vibration on stops the belt.

<!---->

## Supported protocols

This integration supports three BLE communication protocols:

### WiLink (legacy)

The original protocol used by most KingSmith/WalkingPad devices, based on the `ph4-walkingpad` library. Communicates over BLE service `0xFE00`. This is the default for all devices except those matched below.

#### Early A1 (WPA1F, 2019): telemetry only

An early A1 exposes the WiLink characteristics FE01/FE02 under service FEE7
instead of FE00. `walkingpad-controller` recognizes it by this GATT layout,
not by its name (it advertises `Walkingpad`, like other models), and then
only reads its status. It reassembles fragmented status indications, checks
their checksum, and writes nothing but the status query.

Only status queries have been verified on this hardware. Belt, speed, stop and
sound controls are therefore not offered for this device, even with remote
control enabled in the integration options. Stay Connected and Reconnect remain
available. The integration learns this on the first connection and reloads the
entry once; after that it is known from the start.

Stationary status reception has been tested on a physical WPA1F; readings during
walking have not been verified. An unrecognized raw belt-state code is left
unknown rather than interpreted as running/stopped; speed and mode are still
reported. The phone app and HA share the device's single BLE connection.

### FTMS (Fitness Machine Service)

Newer KingSmith treadmills (BLE names such as `KS-HD-*`, `KS-AP-*`, `KS-MC21-*`) use the standard Bluetooth FTMS protocol (service `0x1826`) instead of the proprietary WiLink protocol. The integration auto-detects which protocol to use based on the device's BLE advertisement name. If the name entered during manual setup doesn't match a known prefix, the integration remembers the name the treadmill advertises once Home Assistant has seen it (this needs a scan response, i.e. reasonable signal at an active proxy) and otherwise probes the device's services.

**FTMS-specific details:**
- Speed range and increment are read from the device at connection time (e.g. 1.0-6.0 km/h in 0.1 km/h steps for the KS-Z1D)
- Sensors: instantaneous speed, total distance, step count, elapsed time
- Cold start requires the FTMS Start/Resume command before speed can be set; the speed is only sent once the belt moves
- After Stop, a new start or speed change waits until the belt has run down (otherwise the KS-Z1D ignores it)
- After a BLE connection drop the integration reconnects automatically while Stay Connected is on; commands are not replayed
- The treadmill's own remote control keeps working while Home Assistant is connected through an ESPHome Bluetooth proxy: the integration asks the proxy for a 30–50 ms connection interval (at the proxy default of ~10 ms the KS-Z1D ignores its remote). Needs current ESPHome firmware on the proxy.

### Sperax (wi-linktech WLT6200)

The Sperax P3 Max uses a vendor-specific protocol over BLE service `0xFFF0` rather than FTMS. It is detected from the BLE name `SPERAX_P3MAX`. In addition to the usual sensors, Sperax devices expose incline (0–10) and vibration (0–4) controls and sensors.

Protocol detection is name-based first (with the prefixes above), and falls back to probing the device's BLE services when the name is not conclusive. That fallback is why a device such as the Sperax RM-01, whose name starts with `SPERAX_` but which speaks FTMS, is still handled as FTMS. The detected protocol is remembered, so after a restart the treadmill is connected right away instead of being probed first; if it no longer matches the device, it is detected again.

**Verified devices:**

Brand | Device | BLE Name | Protocol
-- | -- | -- | --
KingSmith | KS-Z1D | KS-HD-Z1D | FTMS ¹
KingSmith | KS-Z1E | KS-HD-Z1E | FTMS ²
KingSmith | R3 (KS-R3Q) | KS-AP-RQ3 | FTMS ³
KingSmith | C2, Korean version (WPS1F) | KS-BDC2 | WiLink ⁴
Sperax | RM-01| SPERAX_RM-01_****** | FTMS
Sperax | P3 Max | SPERAX_P3MAX | Sperax

¹ Also tested through an ESPHome Bluetooth proxy (active mode); the proxy needs `bluetooth_proxy: active: true` to make connections.

² Reported working by the community ([walkingpad-controller#7](https://github.com/mcdax/walkingpad-controller/issues/7)).

³ Tested with `walkingpad-controller` directly (connect, start, speed, pause, stop). The R3 rejects FTMS STOP while the belt is moving; since [walkingpad-controller 0.6.0](https://github.com/mcdax/walkingpad-controller/releases/tag/v0.6.0), `stop()` pauses first.

⁴ Reported working by the community ([#37](https://github.com/mcdax/hass-walkingpad/issues/37)).

If you have a KingSmith device that uses FTMS (or doesn't work with the legacy protocol), please [open an issue](https://github.com/mcdax/hass-walkingpad/issues) with your device model and BLE name.

**Not supported:** the Toputure TP6 (`ToputureTP6`). It keeps its distance in the vendor-specific FitShow protocol, which this integration does not speak. See [#42](https://github.com/mcdax/hass-walkingpad/issues/42) for details and an alternative.

## FAQ

### My WalkingPad device is not detected

First, make sure no other Bluetooth device is connected to your WalkingPad.

If your device is still not automatically detected by Home Assistant, it's
probably due to the fact that its bluetooth name is unknown. In this
case, you can try to add it manually to Home Assistant.

First, launch a LE scan from your host system (or any other device with a
Bluetooth LE scanner application) to get the MAC address of your WalkingPad
device.

For example, to launch a bluetooth LE scan, on linux, you can run:
```
$> sudo hcitool lescan

LE Scan ...
85:AA:BB:CC:DD:FF KS-ST-A1P
85:AA:BB:CC:EE:FF KS-ST-A1P
```

Note the MAC address (`85:AA:BB:CC:DD:FF` in the previous example), then go to
`Home Assistant` > `Settings` > `Devices and Services` > `Add integration` > Search for `Kingsmith Walkingpad`.

It should open the manual configuration form. Enter the MAC address in the
`Device` form field, any the name of your choice in the `Name` field.
Click on `Submit` and cross your fingers!

If it works, please [open an issue](https://github.com/mcdax/hass-walkingpad/issues) and tell me the Bluetooth name of your
WalkingPad and which model it corresponds to. This will enable me to activate
automatic detection for this model.

## FAQ for developers

### How to enable my bluetooth adapter in the devcontainer ?

I've wasted some time on this problem, so here are a few pointers to get a working development environment.
I assume you're running Linux. Sorry, I don't know how to do this for other operating systems.

Everything is documented on the [Home Assistant Bluetooth page](https://www.home-assistant.io/integrations/bluetooth#additional-details-for-container-core-and-supervised-installs), but here is a summary of the
steps to be performed **on your host system**:

#### 1. Install and enable DBus-Broker

See the [official dbus-broker instructions](https://github.com/bus1/dbus-broker/wiki) for more details. On Ubuntu I had to run the following commands:

```
sudo apt install dbus-broker
sudo systemctl enable dbus-broker.service
sudo systemctl --global enable dbus-broker.service

reboot
````

#### 2. Ensure that bluez is installed

You need to have Bluez >= 5.63 installed on your host system.

#### 3. Ensure that your dbus socket is in /run/dbus

It should be OK in most case, but if your DBus socket is not
in `/run/dbus`, you might have to tweak the .devcontainer.json (see `runArgs`).
#### 4. Profit

Then, you can run the devcontainer and start Home Assistant with `scripts/develop`.

You might have a TLS error on the first run in the logs. Just restart the command and everything should be fine, your bluetooth adapter should be detected by Home Assistant.

## Acknowledgements

This project is a fork of [madmatah/hass-walkingpad](https://github.com/madmatah/hass-walkingpad), which uses [ph4-walkingpad](https://github.com/ph4r05/ph4-walkingpad) for legacy WiLink protocol support. Thanks [@madmatah](https://github.com/madmatah) and [@ph4r05](https://github.com/ph4r05)!

This project takes inspiration and code from [@indiefan](https://github.com/indiefan)'s [king smith](https://github.com/indiefan/king_smith) custom integration.

FTMS protocol support is provided by the [walkingpad-controller](https://github.com/mcdax/walkingpad-controller) library.

***

[commits-shield]: https://img.shields.io/github/commit-activity/y/mcdax/hass-walkingpad.svg?style=for-the-badge
[commits]: https://github.com/mcdax/hass-walkingpad/commits/main
[license-shield]: https://img.shields.io/github/license/mcdax/hass-walkingpad.svg?style=for-the-badge
[releases-shield]: https://img.shields.io/github/release/mcdax/hass-walkingpad.svg?style=for-the-badge
[releases]: https://github.com/mcdax/hass-walkingpad/releases
