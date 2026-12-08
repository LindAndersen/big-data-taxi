# Frontend
## Run locally

First follow the [backend instructions](../backend/README.md) to connect through
the PostgreSQL port-forward, seed development data, and start the API.

In another terminal, from the repository root:

```sh
cd components/frontend
npm ci
cp -n .env.example .env.local # if you have set a custom timestamp
npm run dev
```

Open the Vite URL at `/explorer` or `/overview`. Vite forwards `/api` requests to
the local backend on port 3001; only the backend connects to PostgreSQL.

`VITE_DEMO_NOW` in `.env.local` sets the fixed clock. Its default matches the seed:
January 15, 2025 at noon New York. Restart Vite after changing it.

## Port-forward the deployed frontend

```sh
kubectl -n bd-gr-02 port-forward svc/taxi-platform-frontend 8080:80
```

Open `http://localhost:8080/explorer` or `http://localhost:8080/overview`.
This uses the deployed backend; local frontend and backend processes are not needed.
