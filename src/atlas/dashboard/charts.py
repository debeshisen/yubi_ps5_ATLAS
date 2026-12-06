"""Plotly charts over supplied persisted series only."""
from __future__ import annotations

import plotly.graph_objects as go


def nav_figure(values: list[tuple[str, int]], title: str = "Portfolio NAV") -> go.Figure:
    fig = go.Figure()
    if values:
        x, y = zip(*values)
        fig.add_trace(go.Scatter(x=x, y=y, mode="lines", name="NAV", line={"color": "#54d6b2", "width": 3}))
    fig.update_layout(title=title, template="plotly_dark", height=360,
        margin={"l": 15, "r": 15, "t": 55, "b": 20}, yaxis_title="INR paise", hovermode="x unified")
    return fig


def allocation_figure(labels: list[str], values: list[int]) -> go.Figure:
    fig = go.Figure()
    if labels and values:
        fig.add_trace(go.Pie(labels=labels, values=values, hole=0.62, textinfo="label+percent",
            marker={"colors": ["#54d6b2", "#7192f5", "#f0b95b", "#bb89ef", "#6084a2"]}))
    fig.update_layout(template="plotly_dark", height=330,
        margin={"l": 10, "r": 10, "t": 25, "b": 10}, showlegend=False)
    return fig


def series_figure(series: list[tuple[str, float]], *, name: str, title: str) -> go.Figure:
    fig = go.Figure()
    if series:
        x, y = zip(*series)
        fig.add_trace(go.Scatter(x=x, y=y, mode="lines", name=name, line={"width": 2.5}))
    fig.update_layout(title=title, template="plotly_dark", height=360,
        margin={"l": 15, "r": 15, "t": 55, "b": 20}, hovermode="x unified")
    return fig


def bar_figure(labels: list[str], values: list[int], *, title: str, y_title: str = "Records") -> go.Figure:
    fig = go.Figure()
    if labels and values:
        fig.add_trace(go.Bar(x=labels, y=values, marker_color="#54d6b2", text=values, textposition="auto"))
    fig.update_layout(title=title, template="plotly_dark", height=360,
        margin={"l": 15, "r": 15, "t": 55, "b": 20}, yaxis_title=y_title, hovermode="x unified")
    return fig
