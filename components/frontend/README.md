# Frontend

Use Node 22.13+ within 22.x, or Node 24+. From the repository root:

```sh
cd components/frontend
npm ci
cp .env.example .env.local
npm run dev
```

Start the [backend](../backend/README.md) with a configured PostgreSQL connection,
then open the Vite URL at `/explorer` or `/overview`. Vite forwards relative
`/api` requests to `127.0.0.1:3001`; database credentials stay in the backend.

`VITE_DEMO_NOW` sets the fixed clock (default: January 15, 2025 at noon New York).
Restart Vite after changing it. The seeded database has January 13–17 data for
three zones; missing dates/zones remain unavailable, with no generated fallback.

```sh
npm run lint
npm run build
```

In Kubernetes, Nginx serves the built app and proxies `/api` to the backend
Service. Environment files are excluded from images; the fixed clock uses its
existing default. See [image and deployment commands](../../deploy/helm/taxi-platform/README.md).
