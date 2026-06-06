# Test Board Fixtures

Minimal synthetic KiCad PCB files for integration and unit tests. These are NOT real designs.

## Boards

### `simple_passives.kicad_pcb`
R1, R2, C1, C2, FB1 on VCC/GND with two signal nets. No ICs. Tests passive-only boards: parser confidence, completeness auto-classification.

### `single_ic_board.kicad_pcb`
U1 (MCU) + two decoupling caps + two I2C pull-ups. Has VCC/GND power nets. Tests high-confidence parsing, IC coverage detection.

### `known_bad_board.kicad_pcb`
U1 (MCU) connected only to signal nets — no GND or VCC. Designed to trigger `no_power_nets_on_active_board` failed check and `confidence=low`.
