"""Loaded by every lesson's Python run: charts are saved as plot_1.png, plot_2.png… instead of opening a window, so
the studio can show them in the lesson video."""
try:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as _plt

    _n = [0]

    def _show(*_a, **_k):
        for num in _plt.get_fignums():
            _n[0] += 1
            _plt.figure(num).savefig(f"plot_{_n[0]}.png", dpi=110, bbox_inches="tight")
        _plt.close("all")

    _plt.show = _show
    import atexit

    atexit.register(_show)  # charts drawn but never shown are saved too
except Exception:  # noqa: BLE001 - matplotlib not installed: nothing to do
    pass
