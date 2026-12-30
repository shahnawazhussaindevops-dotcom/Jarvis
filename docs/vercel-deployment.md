# Vercel deployment

Jarvis uses a monorepo: the Next.js app is in `frontend/`, while the Express API remains in `backend/` for Lambda and EKS.

## Required project settings

In the Vercel project connected to this repository, open **Settings → Build and Deployment** and set:

| Setting | Value |
| --- | --- |
| Root Directory | `frontend` |
| Framework Preset | Next.js |
| Install Command | `npm ci` |
| Build Command | `npm run build` |
| Output Directory | `.next` |

The same values are stored in `frontend/vercel.json`. Vercel reads that file relative to the configured Root Directory, so do not keep a second build config at the repository root.

**Root Directory is a Vercel project setting.** It cannot be added to `vercel.json`; the published config schema rejects that property. Changing this setting is required for an existing project that is currently building from the repository root.

After saving the settings, trigger a new deployment (or redeploy the failed production deployment). A successful build should show `next build` running inside `frontend`, followed by generation of the `.next` output.

## Backend connection

Set the Vercel environment variable `BACKEND_URL` to the HTTPS URL of the deployed backend/Lambda endpoint. The browser continues to call the existing `/api/[...path]` proxy; no backend credentials belong in frontend code or browser-exposed environment variables.

The frontend uses Vercel's Next.js runtime. Lambda and EKS continue to use their existing standalone/static-export and Express packaging paths.

## Local verification

From the repository root:

```bash
npm run typecheck
npm --prefix backend test
npm --prefix frontend run build
```

To simulate Vercel's Next.js output mode locally:

```bash
VERCEL=1 npm --prefix frontend run build
```

The production frontend build may need access to Google Fonts. If the build environment blocks that network request, use the same font-access workaround as the existing build process; do not change the app's font tokens to hide a deployment configuration problem.
