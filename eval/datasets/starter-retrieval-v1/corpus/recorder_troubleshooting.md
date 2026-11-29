# Recorder Troubleshooting

## Error Codes

| Code | Meaning | Action |
|---|---|---|
| E-101 | Field unit not responding | Check the line cable and the battery of the unit |
| E-204 | Time sync lost | Verify GPS antenna placement; wait for 4 satellites |
| E-317 | Disk nearly full | Swap the data disk before the next swath |
| E-420 | Leakage below threshold | Retest the string; replace if it fails twice |
| E-508 | Sweep similarity too low | Check vibrator force phase and the baseplate |

## Time Synchronisation

All units must be synchronised to GPS time within 1 microsecond. If a unit reports a time sync error after moving to a new line, place the GPS antenna with a clear view of the sky, away from trees and the truck body, and power-cycle the unit.

## Data Quality

The quality control display flags any trace with RMS noise above 50 microvolts. Persistent noise on a single receiver line usually comes from a power line or a pump jack nearby; note the station numbers in the observer log so processing can apply a notch filter.

## Disk Handling

Data disks are swapped at the end of each swath. Label each disk with the crew number, the date and the first and last shot record numbers before it leaves the recording truck.
