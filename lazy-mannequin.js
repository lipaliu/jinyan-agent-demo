let modulePromise;

export function loadMannequin() {
  return modulePromise ||= import('./mannequin3d.js').catch(error => {
    modulePromise = null;
    throw error;
  });
}

export class LazyMannequin {
  constructor(canvas, onTimelineUpdate) {
    this.pending = new Map();
    let loading = false;
    const observer = new IntersectionObserver(([entry]) => {
      if (!entry.isIntersecting || loading) return;
      loading = true;
      void loadMannequin().then(({ ParametricMannequinRenderer }) => {
        this.renderer = new ParametricMannequinRenderer(canvas, onTimelineUpdate);
        for (const [method, args] of this.pending) this.renderer[method](...args);
        this.pending.clear();
        observer.disconnect();
      }).catch(() => { loading = false; });
    });
    observer.observe(canvas);
  }

  apply(method, args) {
    if (this.renderer) this.renderer[method](...args);
    else {
      this.pending.delete(method);
      this.pending.set(method, args);
    }
  }

  setMode(...args) { this.apply('setMode', args); }
  setBody(...args) { this.apply('setBody', args); }
  setPlaying(...args) { this.apply('setPlaying', args); }
  setDynamicKeyframes(...args) { this.apply('setDynamicKeyframes', args); }
  setPose(...args) { this.apply('setPose', args); }
  setMotionMode(...args) { this.apply('setMotionMode', args); }
  setTimelineProgress(...args) { this.apply('setTimelineProgress', args); }
}
