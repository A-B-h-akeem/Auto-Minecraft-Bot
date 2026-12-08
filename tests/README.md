# Tests
Sample bridge messages (docs/interface.md) so B and C can test without the game running.

| File | Source |
|---|---|
| `fixtures/observation_spawn.json` | **Real** `/observe` capture: seed 12345 spawn, empty inventory, morning |
| `fixtures/observation_night_mobs.json` | **Real** `/observe` capture: night, tools in inventory, cow + zombie + dropped apple nearby |
| `fixtures/action_mine_logs.json` | Example `/execute` request (the one that produced `result_success.json`) |
| `fixtures/result_success.json` | **Real**: mined 3 oak logs |
| `fixtures/result_error.json` | **Real**: `PrimitiveError`, no iron ore nearby |
| `fixtures/result_timeout.json` | **Real**: long walk stopped at 5 s |
| `fixtures/result_death.json` | **Real**: bot killed mid-program; `Death` error, respawned observation |
