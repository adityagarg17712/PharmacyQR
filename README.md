# PharmacyQR

## Run
```bash
python -m venv venv && source venv/bin/activate      # Windows: venv\Scripts\activate
pip install -r requirements.txt
python app.py
```
Open http://localhost:5001. The database (`pharmacyqr.db`) is created automatically with demo data.
To keep your old data, copy your existing `pharmacyqr.db` next to `app.py` before the first run.

For QR codes to open on a phone, the phone must be on the same Wi-Fi (the app puts your PC's LAN IP in
the QR automatically), or set `BASE_URL=https://your-domain` when deployed.

## Demo logins
| Role | Username | Password |
|---|---|---|
| Pharmacist | pharmacist | pharmacist123 |
| Caretaker | caretaker | caretaker123 |
| Patient | phone `7581853400` (no password) | – |

## Layout
- `app.py` – backend (only `static/` is public; code and DB are not downloadable)
- `static/` – all HTML / CSS / JS

## Env vars
`PORT`, `SECRET_KEY`, `BASE_URL`, `FLASK_DEBUG=1` (local only), `PHARMACIST_SIGNUP_CODE`
