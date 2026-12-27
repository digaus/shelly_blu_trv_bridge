# Shelly BLU TRV Bridge — experimental 0.1.0

This **unofficial** Home Assistant custom integration connects a Shelly BLU TRV through a regular mains-powered Shelly acting as gateway. Everything runs over the gateway's **local** RPC interface (HTTP, and a WebSocket for the search). No Shelly Cloud is used.

- **Reading** uses the TRV's own BTHome broadcasts, which the gateway receives. The TRV is not contacted and does not have to be paired.
- **Setting the temperature** and everything else that is stored in the TRV opens a BLE connection from the gateway to the TRV. This needs pairing.

Requirements: Home Assistant 2026.11 or newer, and a mains-powered Gen3 or Gen4 Shelly with firmware 2.3.0 or newer as gateway (Gen4 devices: Matter mode, not Zigbee).

## Install

1. Open the repository in the Marketplace of your Home Assistant and download it:

   [![Open this repository in the Marketplace of your Home Assistant.](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=digaus&repository=shelly_blu_trv_bridge&category=integration)

   If the button does not find it, go to Settings > Marketplace > **Add from link** and enter `https://github.com/digaus/shelly_blu_trv_bridge`. Home Assistant asks you to connect a GitHub account for this.

   Without the Marketplace, copy `custom_components/shelly_blu_trv_bridge` into the `config/custom_components/` folder of your Home Assistant.
2. Restart Home Assistant.
3. Add the integration and choose your Shelly gateway:

   [![Add this integration to your Home Assistant.](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=shelly_blu_trv_bridge)

   Or go to Settings > Devices & services > Add integration > **Shelly BLU TRV Bridge (Experimental)**.

   Suitable devices on your network are found over mDNS, and the official Shelly integration is not needed for this. If yours is missing, for example because it is in another subnet, enter its IP address.
4. The dialog for your first TRV follows, see below. You can also close it and add TRVs later.
5. A diagnostic sensor for active BLE GATT connections appears on the gateway's device page. `0` is normal.

## Add BLU TRVs

The dialog for the first TRV opens right after the gateway was added. For every further TRV, go to Settings > Devices & services > **Shelly BLU TRV Bridge (Experimental)** and choose **Add BLU TRV**. Home Assistant offers this only there, not on the gateway's device page.

1. The gateway searches for TRVs for 40 seconds. The list appears with the first one, and you can choose yours right away while others are still being added. The one with the strongest signal comes first. TRVs of your neighbors can be in the list too. If yours is missing in the end, choose **Add BLU TRV** to search again, if needed with the TRV closer to the gateway, or enter its Bluetooth address.
2. Give the TRV a name. Adding it to the gateway takes about 30 seconds.
3. Pair the gateway with the TRV. This is needed to set the temperature, for an external temperature sensor, and for all settings. Press the reset button next to the battery cover of the TRV **once, briefly**, and then choose **Pair now** right away. Pairing can take up to a minute. Pressing the reset button three times starts Zigbee pairing, and holding it for more than 30 seconds resets the TRV.

   If it fails, you can try again. With **Later**, you add the TRV without pairing. This step is left out if the gateway still has a pairing with the TRV from before. If you have reset the TRV since then, pair it again as described below.
4. If you like, choose an [external temperature sensor](#external-temperature-sensor). It only works while the TRV is paired. Leave this step empty to skip it.
5. Home Assistant saves the TRV when you submit this last step. If you closed the dialog earlier, just add the TRV again. The thermostat shows the target and current temperature, and sensors for battery and pairing appear. The settings stay unavailable until the TRV is paired.

To pair a TRV later, press its reset button in the same way, and then right away **Press** next to **Pair** on its device page in Home Assistant. Home Assistant shows no progress there, but the **Paired** sensor turns on when it is done, and an error is shown as a message. The gear icon next to the TRV on the integration page opens a menu, where **Pair with the gateway** does the same and explains the steps.

The pairing is stored on the gateway. To undo it, use `BLE.DeletePairedDevice` there.

To remove a TRV, first switch it back to its own temperature sensor if you chose another one, see below. Then delete it on the integration page. This also deletes its device and entities in Home Assistant. The gateway keeps its BTHome device until you delete it there, for example with `BTHome.DeleteDevice`.

## Settings, boost and schedules

All of this needs pairing. It appears on the TRV's device page shortly after that.

- **Boost** is a preset of the thermostat. It opens the valve completely for the time set in **Boost duration**, at most 4 hours. Choose the preset "None" to end it early.
- **Switches:** Child lock, Silent mode and Flip display. Accelerated heating and Power saving exist too, but are disabled at first.
- **Temperature offset** corrects the TRV's own sensor.
- **Calibrate** starts a calibration of the valve. It takes up to 10 seconds, and the result is read afterwards.
- **Problem sensors:** Calibration, Mounting and Battery power turn on when the TRV reports that error. External temperature missing exists too, but is disabled at first.
- **Schedule rules** shows how many rules are enabled in the TRV, and all rules as an attribute. Two actions change them:

  ```yaml
  action: shelly_blu_trv_bridge.set_schedule_rule
  target:
    entity_id: climate.living_room
  data:
    time: "07:00"
    temperature: 21
    days: [mon, tue, wed, thu, fri]
  ```

  This adds a rule. With `rule_id`, it replaces an existing one, and `enabled: false` turns it off. `shelly_blu_trv_bridge.remove_schedule_rule` removes the rule with the given `rule_id`. The TRV holds up to 10 rules and follows them without Home Assistant. According to Shelly, gateways regularly broadcast the time for devices that need it.

The TRV does not broadcast any of this, and every read costs battery. So the integration reads it after pairing, after a restart of Home Assistant, with every change, and otherwise **once a day**. Errors and settings changed on the TRV itself can therefore be outdated. A boost started on the TRV is not shown, and cannot be ended from Home Assistant, until the next read. **Read settings** reads everything right away.

## External temperature sensor

The TRV measures close to the radiator. It can regulate by another sensor in the room instead. **This only works while the TRV is paired with the gateway.** You can choose the sensor while you add the TRV. To choose or change it later, click the gear icon next to the TRV on the integration page and choose **External temperature sensor**. There are two kinds of sensors:

- BTHome temperature sensors that are set up on the gateway, for example a Shelly BLU H&T. Add yours on the gateway first if it is missing.
- Any temperature sensor in Home Assistant.

To switch back to the TRV's own sensor, clear the choice in the dialog behind the gear icon.

The integration sends the temperature when it has changed by at least 0.2 °C, at most every 5 minutes, and at least every 30 minutes. These are about 50 to 290 connections a day, so **the TRV's batteries will not last as long**. If the sensor has reported nothing for 2 hours, the TRV is switched back to its own sensor until there is a new value. This can also happen with a sensor that only reports changes, when the temperature stays the same. This only works while Home Assistant is running. Shelly does not document how long a TRV keeps using the last value without it.

As the current temperature, the thermostat shows the one that was last sent to the TRV. It can differ slightly from the sensor, because small changes are not sent. If nothing could be sent for an hour, it shows the TRV's own temperature again. Two sensors on the device page show both: **TRV temperature** is what the TRV measures itself, and **External temperature** is what was last sent to it. The second one exists only if you chose an external sensor.

The thermostat's attribute `external_status` shows the state: `waiting`, `active`, `no value, own sensor used` or `switching back`.

## Features / limitations

- Several TRVs per gateway, each with target temperature, room temperature, battery level and pairing state. A TRV that does not respond does not make the others unavailable.
- Values are read from the gateway every 30 seconds. TRVs that are due at about the same time share one read. This does not use the TRVs' batteries.
- If the gateway is unreachable or has received no broadcast for 15 minutes, the TRV is unavailable. The reason is in the Home Assistant log.
- The clocks of the gateway and Home Assistant must roughly match, because the age of a broadcast is calculated from them.
- A new target temperature is verified by reading it back. The integration retries once if the TRV does not answer, so this can take up to two minutes. Everything that contacts a TRV runs one after another, so a TRV that does not answer delays the others. If the temperature of a waiting TRV is changed again, only the newest value is set. Errors such as a missing pairing are shown in Home Assistant.
- The gateway allows two BLE GATT client connections at once. The integration uses only one at a time and closes it right away. The other one stays free, for example for scripts.
- The search finds TRVs by their Bluetooth name, which starts with `SBTR-`.
- The gateway stores at most 20 pairings, including those with other devices.
- The thermostat allows only temperatures between the minimum and maximum set in the TRV, and never less than 4 or more than 30 °C.
- Schedule rules that set a valve position instead of a temperature are shown, but cannot be created.
- No Zigbee or cloud fallback.
- The gateway must be reachable over local HTTP RPC **without authentication**. Do not expose port 80 to the internet; use a trusted LAN.
- This is a prototype. Reading has been tested with one real TRV and a gateway. **Pairing, setting the temperature, using several real TRVs, and everything under "Settings, boost and schedules" and "External temperature sensor" have not been tested on a real device.** They follow Shelly's documentation.

## Sources

- [Shelly BLE RPC/GATT client API](https://shelly-api-docs.shelly.cloud/gen2/ComponentsAndServices/BLE/)
- [Shelly BLU TRV GATT characteristics](https://shelly-api-docs.shelly.cloud/docs-ble/Devices/BLU_ZB/trv/)
- [Shelly BLU TRV schedules](https://shelly-api-docs.shelly.cloud/docs-ble/Devices/BLU_ZB/schedules)
- [RPC over GATT](https://github.com/mongoose-os-libs/rpc-gatts), used to switch back to the TRV's own sensor
- [Shelly BTHome components](https://shelly-api-docs.shelly.cloud/gen2/DynamicComponents/BTHome/)
- [HACS repository format](https://hacs.dev/docs/publish/integration/)

## License

[MIT](LICENSE). This project is not affiliated with or endorsed by Shelly.
