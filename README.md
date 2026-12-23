# Shelly BLU TRV Bridge — experimental 0.1.0

This **unofficial** Home Assistant custom integration connects a Shelly BLU TRV through a regular mains-powered Shelly acting as gateway. Everything runs over the gateway's **local** RPC interface (HTTP, and a WebSocket for the search). No Shelly Cloud is used.

- **Reading** uses the TRV's own BTHome broadcasts, which the gateway receives. The TRV is not contacted and does not have to be paired.
- **Setting the temperature** opens a BLE connection from the gateway to the TRV. This needs pairing.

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
2. Give the TRV a name. Adding it takes about 30 seconds.
3. The thermostat shows the target and room temperature, sensors for battery and pairing, and a button for pairing appear.
4. To set the temperature, pair the gateway with the TRV. Press the reset button next to the battery cover of the TRV **once, briefly**, and then right away **Press** next to **Pair** on the TRV's device page in Home Assistant. Pressing the reset button three times starts Zigbee pairing, and holding it for more than 30 seconds resets the TRV.

   Pairing can take up to a minute. Home Assistant shows no progress, but the **Paired** sensor turns on when it is done, and an error is shown as a message. The gear icon next to the TRV on the integration page opens a dialog that does the same.

   The pairing is stored on the gateway. To undo it, use `BLE.DeletePairedDevice` there.

To remove a TRV, delete it on the integration page. This also deletes its device and entities in Home Assistant. The gateway keeps its BTHome device until you delete it there, for example with `BTHome.DeleteDevice`.

### Features / limitations

- Several TRVs per gateway, each with target temperature, room temperature, battery level and pairing state. A TRV that does not respond does not make the others unavailable.
- Values are read from the gateway every 30 seconds. TRVs that are due at about the same time share one read. This does not use the TRVs' batteries.
- If the gateway is unreachable or has received no broadcast for 15 minutes, the TRV is unavailable. The reason is in the Home Assistant log.
- The clocks of the gateway and Home Assistant must roughly match, because the age of a broadcast is calculated from them.
- A new target temperature is verified by reading it back. The integration retries once if the TRV does not answer, so this can take up to two minutes. Setting temperatures and pairing run one after another, so a TRV that does not answer delays the others. If the temperature of a waiting TRV is changed again, only the newest value is set. Errors such as a missing pairing are shown in Home Assistant.
- The gateway allows two BLE GATT client connections at once. The integration uses only one at a time, for setting temperatures and for pairing, and closes it right away. The other one stays free, for example for scripts.
- The search finds TRVs by their Bluetooth name, which starts with `SBTR-`.
- The gateway stores at most 20 pairings, including those with other devices.
- No boost, schedules, Zigbee or cloud fallback.
- The gateway must be reachable over local HTTP RPC **without authentication**. Do not expose port 80 to the internet; use a trusted LAN.
- This is a prototype. Reading has been tested with one real TRV and a gateway. **Pairing, setting the temperature and using several real TRVs have not been tested.**

### Sources

- [Shelly BLE RPC/GATT client API](https://shelly-api-docs.shelly.cloud/gen2/ComponentsAndServices/BLE/)
- [Shelly BLU TRV GATT characteristics](https://shelly-api-docs.shelly.cloud/docs-ble/Devices/BLU_ZB/trv/)
- [Shelly BTHome components](https://shelly-api-docs.shelly.cloud/gen2/DynamicComponents/BTHome/)
- [HACS repository format](https://hacs.dev/docs/publish/integration/)

### License

[MIT](LICENSE). This project is not affiliated with or endorsed by Shelly.
