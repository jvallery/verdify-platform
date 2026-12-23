# The controller is dead

Save the plants first: without the controller no heater starts by itself. Follow [The house is cold](house-is-cold.md).

1. If nothing in the greenhouse is on, not one lamp and not one small light, the greenhouse has no power. One breaker
   feeds all of it, the controller included (the owner, December 23, 2026). Switch that one on first.
2. If a heater still switches on and off, the controller works. It needs no network. When no heat is needed, press the
   black button FANS under the lower white box on the north wall: if both fans start, the controller works. Press it
   again to stop them, because no heater runs while they do. At 40 °F or colder the button does nothing.
3. Two white boxes hang on the north wall, one above the other. Open the lower one, which has a hinged lid, and leave
   the upper one shut. Touch only the small breaker at the top right: other parts in the box carry mains voltage. The
   breaker must be on, and the green light "DC OK" on the white power supply below it must shine. With power the
   controller starts by itself.
4. If it stays dead, call the maintainer, who keeps the full image `firmware.factory.bin`. It exists from the next
   controller release on.

**Heat by hand, if nothing else heats**

First try the switch on the electric heater itself, as [The house is cold](house-is-cold.md) describes. If that does not
help, the green board in the lower box has 16 small levers. The maker put them there to switch the relays by hand, and by
its circuit plan they should work without the computer, as long as the board has power. Lever 11 is the gas furnace,
lever 16 the electric heater. The red light beside a lever shows that its relay is on. Nobody has tried the levers here.

- See that the vent is shut.
- Dry hands, dry shoes, dry floor. Move the lever with a dry wooden or plastic pen, not with a finger, and touch nothing
  else in the box. If anything in it is wet, leave it alone.
- Stay there while a heater runs this way: no thermostat stops it.
- Put the lever back before the controller returns, or the heater stays on.

**The board**

It is a KinCony KC868-E16P, marked "E16P-V2.3": an ESP32 computer and 16 relays on one board. No spare was known on
December 23, 2026. A spare must be the same model, because the image looks for the relays and the probes where this board
has them, and it must be the version for 12 volts: there is one for 24, but the power supply in the box gives 12.

The next two parts are work inside the box. Mains voltage is in it and in the box above it, and the small breaker does
not switch all of it off. If you do not work with mains voltage, call an electrician.

**Load a board**

1. If you load a spare, first switch the old board off at the breaker and pull its network cable. Never run two at once:
   both use the same network address.
2. The board needs its 12 volts while you load it: the USB socket brings data, not power. The old board has them as long
   as the breaker is on. A spare needs a 12-volt supply of its own. If there is none, leave the breaker off and move the
   two supply wires from the old board to the same terminals of the spare, DC+ and GND. Then switch the breaker on.
3. The USB socket takes the square plug (type B), as on a printer. Connect it to a computer with a data cable and run,
   with [esptool 5](https://docs.espressif.com/projects/esptool/en/latest/esp32/installation.html):

   ```sh
   esptool --chip esp32 write-flash 0x0 firmware.factory.bin
   ```

   If it finds no board, two tiny buttons help, DL and RST. By the maker's pictures they sit near the USB socket, under
   the green board with the levers: unscrew that one while there is no power. Then switch the power on, hold DL, press
   RST once, let go of DL and run the command again. If the board later restarts again and again, run
   `esptool --chip esp32 erase-flash` and write the full image once more.
4. The file holds passwords: keep it private, and delete it afterwards.
5. Plug the network cable in. Before anything is connected to a spare's relays, the dashboard's page Controller must
   show "Matches the pinned release" and, with the probes connected, 4 under "Probes answering".
6. Wait ten minutes more: the server sends the band, the switches, the light values and the watering programs by itself.

**Move the wires**

Take photos before you loosen a wire. Each wire goes to the same place on the spare:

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

- The probes are on the terminals A+ and B-, the water meter on TXD and GND beside the USB socket.
- The three buttons under the box are on the inputs 14 (HUMID, starts the fogger), 15 (FANS) and 16 (VENT BYPASS, the
  fans with the vent shut).
- The water valves get 24 volts from the transformer at the bottom right of the lower box, marked PS-AC2440D. If no
  valve opens but everything else works, look there.
- The upper box holds five more relays, without moving parts, for the fans, the vent, the fogger and the electric
  heater. They stay there. When one breaks, its machine can stay on: switch that machine off at its plug or breaker.

This comes from the firmware, the maker's [circuit plan](https://www.kincony.com/download/E16P-schematic.pdf) and photos
of April 7, 2026. The photos confirm relays 12 to 16 by the colors of their wires. Nobody has checked the others at the
box.

**Not checked yet**

The command: nobody has tried it here. On April 7, 2026 the board was loaded over USB with ESPHome's web installer, and
the controller was silent for two hours.
