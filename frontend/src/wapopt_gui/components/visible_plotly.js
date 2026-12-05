export default {
  template: "<div></div>",
  props: { options: Object, base_component_key: String },
  data() {
    return { last_options: null, pendingUpdate: true, disposed: false };
  },
  async mounted() {
    const [{ default: base }, { Plotly }] = await Promise.all([
      import(new URL("../" + this.base_component_key, import.meta.url)),
      import("nicegui-plotly"),
    ]);
    if (this.disposed) return;
    this.base = base;
    this.Plotly = Plotly;
    this.update();
    this.$nextTick(() => {
      if (this.disposed) return;
      this.resizeObserver = new ResizeObserver(() => {
        if (!this.displayed()) return;
        if (this.pendingUpdate) this.update();
        else if (this.options.config?.responsive !== false) this.Plotly.Plots.resize(this.$el);
      });
      this.resizeObserver.observe(this.$el);
    });
  },
  unmounted() {
    this.disposed = true;
    this.resizeObserver?.disconnect();
  },
  methods: {
    displayed() {
      return this.$el.isConnected && this.$el.getClientRects().length > 0 &&
        getComputedStyle(this.$el).visibility === "visible";
    },
    update() {
      if (!this.base || !this.Plotly || !this.displayed()) {
        this.pendingUpdate = true;
        return;
      }
      this.pendingUpdate = false;
      this.base.methods.update.call(this);
    },
    set_handlers() {
      this.base.methods.set_handlers.call(this);
    },
    async run_plot_method(...args) {
      return await this.base.methods.run_plot_method.call(this, ...args);
    },
  },
};
