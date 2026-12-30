'use client';

import { useRef, type ReactNode } from 'react';
import BeamStage, { type AuthPhase } from './BeamStage';
import styles from './login.module.css';

export interface LoginViewProps {
  phase: AuthPhase;
  /** index (0-2) of the step currently running while phase is "auth" */
  step: number;
  onSignIn: () => void;
  /** Jarvis's existing logo (icon + wordmark) so it keeps its own font and size */
  logo: ReactNode;
  /** small icon on the button; pass the Jarvis mark */
  buttonIcon?: ReactNode;
  /** button text; defaults to the Checkpoint wording */
  buttonLabel?: string;
  /** Disables the button when no sign-in method is available on this environment. */
  disabled?: boolean;
  /** Shown under the button when sign-in fails or is unavailable. */
  error?: string | null;
  /** Fades the whole page out before the app loads. */
  leaving?: boolean;
  /** Small control in the top-right corner, such as the day and night switch. */
  action?: ReactNode;
}

export default function LoginView({
  phase,
  step,
  onSignIn,
  logo,
  buttonIcon,
  buttonLabel = 'Company sign in',
  disabled = false,
  error = null,
  leaving = false,
  action = null,
}: LoginViewProps) {
  const btnRef = useRef<HTMLButtonElement>(null);
  const idle = phase === 'idle';
  const heading = phase === 'done' ? 'Welcome' : phase === 'auth' ? 'Signing you in' : 'Sign in';

  return (
    <main className={styles.page} style={{ opacity: leaving ? 0 : 1, transition: 'opacity 500ms cubic-bezier(0.22, 1, 0.36, 1)' }}>
      <BeamStage phase={phase} step={step} anchorRef={btnRef} />
      <header className={styles.logo}>{logo}</header>
      {action ? <div className={styles.action}>{action}</div> : null}
      <div className={styles.top} />
      <div className={styles.center} aria-live="polite">
        <h1 className={styles.title}>{heading}</h1>
        <button
          ref={btnRef}
          type="button"
          className={styles.btn}
          onClick={onSignIn}
          disabled={!idle || disabled}
          tabIndex={idle ? 0 : -1}
          style={{ opacity: idle ? 1 : 0 }}
        >
          {buttonIcon}
          <span>{buttonLabel}</span>
        </button>
        {error && idle ? (
          <p role="alert" className={styles.error}>
            {error}
          </p>
        ) : null}
      </div>
      <div className={styles.bottom} />
    </main>
  );
}
