"""Plotly component that only renders and resizes displayed graphs."""

from nicegui import ui


class VisiblePlotly(ui.plotly, component="visible_plotly.js"):
    def __init__(self, figure):
        super().__init__(figure)
        # Resolve the original component relative to this component's URL, so
        # its existing update and event handling remain in use.
        self._props["base_component_key"] = ui.plotly.component.key
