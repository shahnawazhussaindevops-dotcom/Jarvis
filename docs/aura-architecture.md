# Aura architecture

Aura is the visible reasoning layer. The browser still talks to one Jarvis intelligence; there is no model picker and no second chat surface.

```text
React workspace (existing pages + additive Aura components)
  └─ /api catch-all proxy (backend URL stays server-side)
      └─ Express API
          ├─ brain router: knowledge, request, or hybrid onboarding
          ├─ governed request workflow: preview -> explicit confirm -> verify
          └─ Aura reasoning team
              ├─ router and skill selection
              ├─ environment and telemetry specialists (backend only)
              ├─ knowledge retrieval and operational memory
              ├─ live roster, owner, and change-window reads
              ├─ deterministic signal distillation
              ├─ one bounded synthesis call
              └─ redaction and reply verification
```

## Token discipline

- At most two specialised playbooks are selected, with the existing baseline.
- Facts are deduplicated and capped before synthesis; retrieved knowledge is included without dumping raw source responses.
- History is compressed to the latest eight turns and each turn is bounded.
- Aura uses one synthesis call with a 900-token output ceiling and a fast/deep reasoning ceiling.
- If no model is configured, the deterministic, grounded checklist is used instead of pretending a live analysis ran.
- Demo/offline turns do not call a model, internal memory, or internal environment reads.
- Public health and integration listings use a separate public adapter registry; the internal environment specialist remains backend-only.

## Runtime paths

- **Current Lambda path:** `scripts/build-jarvis-lambda.mjs` still pre-renders the UI, bundles the Express handler, and copies the playbooks beside it. The new Aura modules are included by the backend bundle automatically.
- **Future Vercel path:** `frontend/vercel.json` builds only the existing Next.js frontend from the `frontend` Root Directory. Set the Vercel environment variable `BACKEND_URL` to the HTTPS backend/Lambda endpoint. The existing `/api/[...path]` route remains the only browser-to-backend bridge; no backend credential belongs in frontend code or environment variables exposed to the browser. Model and deep-model settings belong on the backend, and the deep model stays unset until provisioned. See `docs/vercel-deployment.md` for the required project settings.

## Interface additions

`frontend/src/components/AuraReasoning.tsx` is an optional, collapsible reasoning panel. It uses the existing theme variables, Lucide SVG icons, 44px controls, and the existing reduced-motion rules. It is rendered only when the backend supplies Aura metadata; existing messages and pages are otherwise unchanged.
