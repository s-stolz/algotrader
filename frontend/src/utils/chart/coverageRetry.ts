export class CoverageRetry {
  private timer?: ReturnType<typeof setTimeout>;
  private delay = 500;

  get scheduled() {
    return this.timer !== undefined;
  }

  schedule(retry: () => void) {
    if (this.scheduled) return;
    this.timer = setTimeout(() => {
      this.timer = undefined;
      retry();
    }, this.delay);
    this.delay = Math.min(this.delay * 2, 30000);
  }

  reset() {
    clearTimeout(this.timer);
    this.timer = undefined;
    this.delay = 500;
  }
}
