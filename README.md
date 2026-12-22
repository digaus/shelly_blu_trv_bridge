# Shelly BLU TRV Bridge — experimental 0.1.0

This **unofficial** Home Assistant custom integration controls a Shelly BLU TRV over a Shelly gateway's **local** HTTP RPC and BLE GATT Client (Shelly gateway firmware >= 2.3.0). No Shelly Cloud is used.

## Install now (without a TRV)

1. Copy `custom_components/shelly_blu_trv_bridge` into your Home Assistant's `config/custom_components/` folder.
2. Restart Home Assistant.
3. Go to Settings > Devices & services > Add integration > **Shelly BLU TRV Bridge (Experimental)**.
4. Enter your Shelly gateway IP and **leave the BLU TRV Bluetooth address blank**.
5. A diagnostic sensor for active BLE GATT connections will appear; `0` is normal without a TRV.

You **cannot** install this local ZIP directly into HACS: HACS/Marketplace custom repositories require a published GitHub repository. The folder structure is HACS-ready if you publish one.

## When you obtain the BLU TRV

1. Update TRV firmware to one exposing the documented GATT characteristics. Put it in BLE pairing mode.
2. Find its actual BLE address (do not reuse your Shelly gateway's own BLE address).
3. **Pair/bond the TRV to the gateway using `BLE.Client.Bond`**, locally via Shelly RPC. The integration currently does NOT automate pairing. If a PIN is required, provide it using the Shelly RPC `pin` parameter. Check `BLE.ListPairedDevices`. Note that some TRV pairing implementations can differ; this has not been hardware-tested.
4. In Home Assistant open the integration > Configure, enter the TRV BLE address, and save.
5. The climate entity will attempt a **secure** connection to read the current target temperature. Only when this succeeds should you try setting a target temperature.

### Features / limitations

- Gateway diagnostic sensor usable today without a TRV.
- Experimental single-TRV climate entity: reads and writes **target temperature only** in 0.1°C GATT units; writes are verified by a readback. Target setpoint is not the measured room temperature.
- No battery %, room temperature, boost, pairing UI, auto-discovery, Zigbee, scheduling, or cloud fallback.
- BLE connections are made on demand with 60-second idle timeout; the gateway supports at most two BLE GATT Client connections. Shelly may drop or time out connections, and sleeping TRVs may be slow to reconnect.
- Gateway must be reachable over local HTTP RPC **without authentication** in this early version. Do not expose port 80 to the public internet; use a trusted LAN.
- Polling a battery-operated TRV may increase battery usage. This prototype uses Home Assistant's default entity polling interval.
- This integration is a prototype, **not tested against physical BLU TRV hardware**. No functional guarantee or production-readiness claim.

### Sources

- [Shelly BLE RPC/GATT client API](https://shelly-api-docs.shelly.cloud/gen2/ComponentsAndServices/BLE/)
- [Shelly BLU TRV GATT characteristics](https://shelly-api-docs.shelly.cloud/docs-ble/Devices/BLU_ZB/trv/)
- [HACS repository format](https://hacs.dev/docs/publish/integration/)
