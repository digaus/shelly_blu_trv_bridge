DOMAIN = "shelly_blu_trv_bridge"
CONF_TRV_ADDR = "trv_addr"
SUBENTRY_TRV = "trv"
SERVICE_UUID = "de8a5aac-a99b-c315-0c80-60d4cbb51225"
TARGET_UUID = "4936d0ba-ff05-472c-907b-6551898fc016"
REQUIRED_METHODS = {
    "BLE.Client.Connect", "BLE.Client.Read", "BLE.Client.Write", "BLE.Client.Bond",
    "BTHome.AddDevice", "BTHome.AddSensor", "Shelly.GetComponents",
}
# BTHome objects in the TRV broadcast as (object id, index). All temperatures share
# one object id and differ only by their order in the packet.
BTHOME_BATTERY = (0x01, 0)
BTHOME_TARGET = (0x45, 0)
BTHOME_CURRENT = (0x45, 1)
