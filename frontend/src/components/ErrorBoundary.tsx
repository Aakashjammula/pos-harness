import { Component, type ErrorInfo, type ReactNode } from "react";

interface ErrorBoundaryProps {
  children: ReactNode;
  /** Optional label for the section that failed (e.g. "Trace", "Settings"). */
  name?: string;
  /** Called when the user clicks the recovery button. */
  onReset?: () => void;
  /** Label for the recovery button (defaults to "Try again"). */
  resetLabel?: string;
  /** Uses full viewport height when wrapping the entire app. */
  fullScreen?: boolean;
}

interface ErrorBoundaryState {
  error: Error | null;
}

/** Catches render/lifecycle errors so a single broken component never blanks the app. */
export class ErrorBoundary extends Component<ErrorBoundaryProps, ErrorBoundaryState> {
  state: ErrorBoundaryState = { error: null };

  static getDerivedStateFromError(error: Error): ErrorBoundaryState {
    return { error };
  }

  componentDidCatch(error: Error, info: ErrorInfo) {
    console.error("[ErrorBoundary]", this.props.name ?? "App", error, info.componentStack);
  }

  private handleReset = () => {
    this.setState({ error: null });
    this.props.onReset?.();
  };

  render() {
    const { error } = this.state;
    if (!error) return this.props.children;

    const { name, resetLabel = "Try again", fullScreen = false } = this.props;
    const heading = name ? `${name} ran into a problem` : "Something went wrong";

    return (
      <div
        role="alert"
        className={`flex ${fullScreen ? "min-h-dvh w-full" : "h-full min-w-0 flex-1"} items-center justify-center bg-bg p-6 text-text`}
      >
        <div className="w-full max-w-md rounded-2xl border border-border bg-surface-sunken p-6 shadow-[var(--shadow)]">
          <div className="mb-3 inline-flex items-center gap-2 rounded-full border border-danger/40 bg-danger-tint px-2.5 py-0.5 text-[12px] font-medium text-danger">
            Unexpected error
          </div>
          <h2 className="text-[16px] font-semibold text-text">{heading}</h2>
          <p className="mt-1.5 text-[13.5px] leading-relaxed text-text-muted">
            A component failed while rendering. You can retry without losing the rest of the app, or reload the page.
          </p>
          {error.message && (
            <pre className="mt-3 max-h-32 overflow-auto rounded-lg border border-border bg-bg px-3 py-2 font-mono text-[12px] whitespace-pre-wrap break-words text-danger">
              {error.message}
            </pre>
          )}
          <div className="mt-5 flex flex-wrap items-center gap-2">
            <button
              type="button"
              onClick={this.handleReset}
              className="rounded-lg bg-text px-3.5 py-1.5 text-[13px] font-medium text-bg transition-opacity hover:opacity-85"
            >
              {resetLabel}
            </button>
            <button
              type="button"
              onClick={() => window.location.reload()}
              className="rounded-lg border border-border bg-bg px-3.5 py-1.5 text-[13px] font-medium text-text-muted transition-colors hover:border-text-muted hover:text-text"
            >
              Reload page
            </button>
          </div>
        </div>
      </div>
    );
  }
}
