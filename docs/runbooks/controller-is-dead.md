# The controller is dead

Save the plants first: without the controller no heater starts by itself. Follow [The house is cold](house-is-cold.md).

1. If a heater still switches on and off, the controller works. It needs no network.
2. Open its white box on the north wall. The small breaker at the top right must be on, and the green light "DC OK" on
   the white power supply below it must shine. With power the controller starts by itself.
3. If it stays dead, call the maintainer, who keeps the full image `firmware.factory.bin`. It exists from the next
   controller release on.

**The board**

It is a KinCony KC868-E16P, marked "E16P-V2.3": an ESP32 computer and 16 relays on one board. No spare was known on
December 23, 2026. A spare must be the same model, because the image looks for the relays and the probes where this board
has them, and it must be the version for 12 volts: there is one for 24, but the power supply in the box gives 12.

**Load a board**

1. If you load a spare, first switch the old board off at the breaker and pull its network cable, which can feed it too.
   Never run two at once: both use the same network address.
2. Give the board its 12 volts: the USB socket brings data, not power. It takes the square USB plug (type B), as on a
   printer. Connect it to a computer with a data cable and run, with
   [esptool 5](https://docs.espressif.com/projects/esptool/en/latest/esp32/installation.html):

   ```sh
   esptool --chip esp32 write-flash 0x0 firmware.factory.bin
   ```

   If it finds no board, hold the board's Boot button and try again. If the board then restarts again and again, run
   `esptool --chip esp32 erase-flash` and write the full image once more.
3. The file holds passwords: keep it private, and delete it afterwards.
4. Before anything is connected to a spare's relays, the dashboard's page Controller must show "Matches the pinned
   release" and, with the probes connected, 4 under "Probes answering".
5. Wait ten minutes more: the server sends the band, the switches, the light values and the watering programs by itself.

**Move the wires**

Mains voltage is in this box and in the box above it, and the small breaker does not switch all of it off. If you do not
work with mains voltage, call an electrician. Take photos before you loosen a wire. Each wire goes to the same number on
the spare:

| Relay | Switches | Relay | Switches |
|---|---|---|---|
| 1 | Mist, west wall | 9 | Wall drip with fertilizer |
| 2 | Mist, west wall, with fertilizer | 10 | Main fertilizer valve |
| 3 | Mist, south wall, with fertilizer | 11 | Gas furnace |
| 4 | Mist, south wall | 12 | Fan 1 |
| 5 | Wall drip | 13 | Fan 2 |
| 6 | Mist, center | 14 | Vent |
| 7 | Center drip with fertilizer | 15 | Fogger |
| 8 | Center drip | 16 | Electric heater |

- The probes are on the terminals A1 and B1 (RS485), the water meter is on pin 5 of the six pins marked HMI, and the
  three push buttons are on the inputs 14 (fogger), 15 (fans) and 16 (fans with the vent shut).
- The box above holds five more relays, without moving parts, for the fans, the vent, the fogger and the electric
  heater. They stay there. When one breaks, its machine can stay on: switch that machine off at its plug or breaker.

This comes from the firmware, the maker's [circuit plan](https://www.kincony.com/download/E16P-schematic.pdf) and photos
of April 7, 2026. Nobody has compared it with the wires.

**Not checked yet**

- The command: nobody has tried it here. On April 7, 2026 the board was loaded over USB with ESPHome's web installer, and
  the controller was silent for two hours.
- What the 16 small levers beside the relays do.
