# Shelly BLU TRV Bridge — experimental 0.1.0

This **unofficial** Home Assistant custom integration connects a Shelly BLU TRV through a regular mains-powered Shelly acting as gateway. Everything runs over the gateway's **local** HTTP RPC. No Shelly Cloud is used.

- **Reading** uses the TRV's own BTHome broadcasts, which the gateway receives. The TRV is not contacted and does not have to be paired.
- **Setting the temperature** opens a BLE connection from the gateway to the TRV. This needs pairing.

Requirements: Home Assistant 2026.11 or newer, and a gateway with firmware 2.3.0 or newer that supports BTHome and the BLE GATT client (Gen4 devices: Matter mode, not Zigbee).

## Install now (without a TRV)

1. Copy `custom_components/shelly_blu_trv_bridge` into your Home Assistant's `config/custom_components/` folder.
2. Restart Home Assistant.
3. Go to Settings > Devices & services > Add integration > **Shelly BLU TRV Bridge (Experimental)**.
4. Enter your Shelly gateway IP and **leave the BLU TRV Bluetooth address blank**.
5. A diagnostic sensor for active BLE GATT connections will appear; `0` is normal without a TRV.

You **cannot** install this local ZIP directly into HACS: HACS/Marketplace custom repositories require a published GitHub repository. The folder structure is HACS-ready if you publish one.

## Add the BLU TRV

1. Find the TRV's BLE address. Do not use the gateway's own BLE address.
2. In Home Assistant open the integration > Configure, enter the address, and save. The first time this takes about 30 seconds, because the gateway adds the TRV to its BTHome devices.
3. The thermostat shows the target and room temperature, and a battery sensor appears.
4. To set the temperature, put the TRV into pairing mode and **pair it with the gateway using `BLE.Client.Bond`** over the local Shelly RPC. The integration does not automate this. `BLE.ListPairedDevices` shows the result.

To remove the TRV, clear the address in the same dialog. This also deletes its device and entities in Home Assistant. The gateway keeps its BTHome device until you delete it there, for example with `BTHome.DeleteDevice`.

### Features / limitations

- One TRV per gateway entry: target temperature, room temperature and battery level.
- Values are read from the gateway every 30 seconds. This does not use the TRV's battery.
- If the gateway is unreachable or has received no broadcast for 15 minutes, the TRV is unavailable. The reason is in the Home Assistant log, or on the integration page if the gateway is unreachable at startup.
- The clocks of the gateway and Home Assistant must roughly match, because the age of a broadcast is calculated from them.
- A new target temperature is verified by reading it back. The integration retries once if the TRV does not answer, so this can take up to two minutes. Errors such as a missing pairing are shown in Home Assistant.
- The gateway supports at most two BLE GATT client connections. A connection is closed after 10 idle seconds.
- No boost, schedules, pairing dialog, auto-discovery, Zigbee or cloud fallback.
- The gateway must be reachable over local HTTP RPC **without authentication**. Do not expose port 80 to the internet; use a trusted LAN.
- This is a prototype. Reading has been tested with a real TRV and gateway, but **setting the temperature has not**.

### Sources

- [Shelly BLE RPC/GATT client API](https://shelly-api-docs.shelly.cloud/gen2/ComponentsAndServices/BLE/)
- [Shelly BLU TRV GATT characteristics](https://shelly-api-docs.shelly.cloud/docs-ble/Devices/BLU_ZB/trv/)
- [Shelly BTHome components](https://shelly-api-docs.shelly.cloud/gen2/DynamicComponents/BTHome/)
- [HACS repository format](https://hacs.dev/docs/publish/integration/)
