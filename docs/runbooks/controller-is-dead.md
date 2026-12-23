# The controller is dead

Save the plants first: without the controller nothing heats the house. Follow [The house is cold](house-is-cold.md).

1. If a heater still switches on and off, the controller works. It needs no network.
2. Check its power and its breaker. With power it starts by itself.
3. If it stays dead, call the maintainer, who keeps the full image `firmware.factory.bin`. It exists from the next
   controller release on.

**Load a board**

1. Switch the old board off. Never run two at once: both use the same network address.
2. Connect the board to a computer with a USB data cable and run, with
   [esptool 5](https://docs.espressif.com/projects/esptool/en/latest/esp32/installation.html):

   ```sh
   esptool --chip esp32 write-flash 0x0 firmware.factory.bin
   ```

   If it finds no board, hold the board's Boot button and try again.
3. The file holds passwords: keep it private, and delete it afterwards.
4. Before anything is connected to a spare's relays, the dashboard's page Controller must show "Matches the pinned
   release" and, with the probes connected, 4 under "Probes answering".
5. Wait ten minutes more: the server sends the band, the switches, the light values and the watering programs by itself.

**Not checked yet**

- The board's model. The image needs an ESP32, and the command refuses any other chip.
- Whether a spare exists. The relays sit on extra chips, so it may have to be the whole relay board.
- The command: nobody has tried it here.
