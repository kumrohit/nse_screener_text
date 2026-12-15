import { Component, type ErrorInfo, type ReactNode } from "react";

/** Keeps one broken page (or the chart drawer) from blanking the whole
 * app: shows the error and a way back. `resetKey` clears it when the
 * user moves on (e.g. to another page). */
export class ErrorBoundary extends Component<
  { children: ReactNode; resetKey?: string; label?: string },
  { error: Error | null }
> {
  state = { error: null as Error | null };

  static getDerivedStateFromError(error: Error) {
    return { error };
  }

  componentDidCatch(error: Error, info: ErrorInfo) {
    console.error(`[${this.props.label ?? "page"}]`, error, info.componentStack);
  }

  componentDidUpdate(prev: { resetKey?: string }) {
    if (prev.resetKey !== this.props.resetKey && this.state.error) this.setState({ error: null });
  }

  render() {
    const { error } = this.state;
    if (!error) return this.props.children;
    return (
      <div className="m-4 max-w-2xl rounded-md border border-down/40 bg-down/5 p-4 text-sm">
        <p className="font-medium text-fg">This {this.props.label ?? "page"} hit an error and stopped.</p>
        <p className="mt-1 font-mono text-xs text-muted">{error.message}</p>
        <div className="mt-3 flex gap-2">
          <button className="rounded border border-line px-2 py-1 text-xs hover:border-accent" onClick={() => this.setState({ error: null })}>
            Try again
          </button>
          <button className="rounded border border-line px-2 py-1 text-xs hover:border-accent" onClick={() => location.reload()}>
            Reload the app
          </button>
        </div>
      </div>
    );
  }
}
