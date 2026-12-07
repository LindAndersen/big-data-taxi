# Backend

Use Node 22.13+ within 22.x, or Node 24+. From the repository root:

```sh
cd components/backend
npm ci
cp .env.example .env
# Set DATABASE_URL in .env to your PostgreSQL database.
npm run build
npm start
```

The API listens on `127.0.0.1:3001`. Start the [frontend](../frontend/README.md)
in another terminal. Startup does not create tables or seed data.

For an initialized development database, `npm run seed` inserts the fictional
January 13–17, 2025 data, skipping existing keys. See [database setup](../../database/README.md).

In Kubernetes, the container listens on `0.0.0.0:3001` and uses `PGHOST`,
`PGPORT`, `PGDATABASE`, `PGUSER`, and `PGPASSWORD` instead of a `.env` file.
Helm takes credentials from the existing PostgreSQL Secret. The frontend's Nginx
proxies `/api` to this backend. See [image and deployment commands](../../deploy/helm/taxi-platform/README.md).
