# Design System Master File — jarvis.lens (Checkpoint Enterprise Family)

## Visual & Interaction Contract
- **Style:** Minimalism & Swiss Enterprise Precision with tactile Apple-grade responsiveness.
- **Color Tokens:** Trust Navy (`#1E3A5F`), Signature Operational Green (`#16A34A`), Precision Blue (`#2563EB`), Slate Alabaster (`#F8FAFC`), Deep Ink (`#0F172A`), Muted Surface (`#E9EEF5`), Accessible Slate (`#475569`, >= 4.5:1 contrast).
- **Typography:** `Lexend` (headings & UI controls) + `Source Sans 3` (`16px` base prose & inputs) + `JetBrains Mono` (code, timestamps, audit pills).
- **Invariants:**
  1. Single unified `Jarvis` intelligence engine — never expose a multi-model dropdown switcher.
  2. Zero template starter-prompt button grids or marketing marquees on the workspace canvas.
  3. Zero emojis used as icons — strictly 1.75px SVG icons (`lucide-react`) with `aria-hidden` or explicit `aria-label`.
  4. Minimum `44x44px` hit areas and `cursor-pointer` on all interactive buttons.
  5. Every destructive action (such as clearing session history) requires a confirm dialog with `Cancel` focused first.
  6. Respect `prefers-reduced-motion`, pause WebGL offscreen, and provide an explicit pause/resume toggle.