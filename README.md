# Weighing Scale API

Simple FastAPI service that reads weight values from a serial-connected scale and exposes them over HTTP.

## Features

- Reads live weight from a serial port (`pyserial`).
- Exposes latest weight via REST endpoint.
- Provides health endpoint with connection/runtime diagnostics.
- Handles reconnect attempts when the serial device is unavailable.
- Configurable via environment variables.

## Project Structure

- `api.py`: FastAPI app, CORS settings, startup/shutdown lifecycle, API models/endpoints.
- `scale_reader.py`: Serial communication logic, parsing, retries, thread-safe latest state.
- `requirements.txt`: Dependency ranges; `requirements.lock`: pinned versions.
- `tests/`: Unit tests (no hardware needed).
- `.env.example`: Sample environment configuration.
- `api.bat`: Windows helper to run uvicorn.

## Requirements

- Python 3.10+

Install dependencies:

```bash
pip install -r requirements.lock
```

## Configuration

The service is configured by environment variables, or a `.env` file next to `api.py`
(real environment variables take precedence):

| Variable | Default | Description |
|---|---|---|
| `SCALE_PORT` | `COM5` | Serial port where scale is connected |
| `SCALE_BAUDRATE` | `9600` | Serial baudrate |
| `SCALE_TIMEOUT` | `1` | Serial read timeout (seconds) |
| `SCALE_MAX_AGE` | `3` | Seconds before a reading is stale |
| `SCALE_MAX_WEIGHT` | `500` | Highest accepted weight (kg) |
| `SCALE_API_KEY` | empty | If set, required in the `X-API-Key` header |
| `CORS_ORIGINS` | empty | Comma-separated allowed browser origins |

### Quick setup

```bash
cp .env.example .env
# then edit values as needed
```

### Example

```bash
export SCALE_PORT=COM5
export SCALE_BAUDRATE=9600
export SCALE_TIMEOUT=1
export CORS_ORIGINS=http://localhost:3000,https://your-odoo-domain.com
```

## Run the Service

### Linux/macOS

```bash
uvicorn api:app --host 127.0.0.1 --port 8000
```

### Windows

```bat
api.bat
```

It listens on `127.0.0.1` only. For network access set `SCALE_API_KEY`, then set
`SCALE_API_HOST=0.0.0.0` as a Windows environment variable (it is not read from `.env`).

## API Endpoints

### `GET /api/weight`

Returns the current stable reading. Send `X-API-Key` when `SCALE_API_KEY` is set (401 otherwise).

#### Success response

```json
{
  "weight": 12.45,
  "unit": "kg",
  "timestamp": "2026-02-16T10:20:30.123456Z"
}
```

#### `503`: no fresh stable reading

```json
{
  "error": "No data yet."
}
```

### `GET /api/health`

`200` with `"status": "ok"` when a fresh reading exists, otherwise `503` with `"degraded"`.

#### Example response

```json
{
  "status": "degraded",
  "running": true,
  "serial_connected": false,
  "port": "COM5",
  "last_timestamp": null,
  "last_error": "Failed to connect: ..."
}
```

## Operational Notes

- Frames must end with CR or LF and look like `+0012.45kg`, optionally prefixed `ST,GS,`.
  Unstable (`US`), overload (`OL`), negative and unreadable frames clear the current weight.
- A scale that only sends on demand (print key) needs a larger `SCALE_MAX_AGE`.
- `last_error` is useful for troubleshooting hardware/port issues without opening logs.
- The reader thread starts with application startup and stops on shutdown.
- If serial connection drops, the reader retries in the background.

## Troubleshooting

### `ModuleNotFoundError: No module named 'serial'`

Install dependencies:

```bash
pip install -r requirements.txt
```

### No data returned from `/api/weight`

- Confirm the scale is connected to the configured `SCALE_PORT`.
- Verify baudrate and serial settings match the scale.
- Check `/api/health` for `serial_connected` and `last_error`.

### CORS issues from frontend/Odoo

Set explicit origins in `CORS_ORIGINS` (comma-separated) instead of wildcard.

## Tests

```bash
pip install -r requirements-dev.txt
python -m unittest discover -s tests
```

## Security & Deployment Recommendations

- Restrict `CORS_ORIGINS` to known frontend domains in production.
- Run behind reverse proxy (Nginx/Caddy) with HTTPS.
- Collect logs centrally for device diagnostics.
