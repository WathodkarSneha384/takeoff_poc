# Running CES_Demo on Railway

The app runs as one Docker service with a volume for drawings and the database.

1. Railway → New Project → **GitHub Repository** → pick this repository.
2. In the service: **Settings → Volumes → Add volume**, mount path **`/data`**.
3. **Variables** (never commit these):
   - `TAKEOFF_PASSWORD` – the sign-in password
   - `TAKEOFF_DATA_DIR` = `/data` (already set in the image)
   - optional AI reading: `TAKEOFF_VISION_PROVIDER=openai`, `TAKEOFF_VISION_MODEL=<model>`, `OPENAI_API_KEY`
4. **Settings → Networking → Generate Domain** → the app is at `https://<name>.up.railway.app`.

Every push to the main branch redeploys automatically. Data on the `/data` volume survives redeploys.
