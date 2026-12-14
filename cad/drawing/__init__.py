"""2D drawings (Stage 6): sheets with hidden-line views of the model, exported to PDF / DXF / SVG / PNG.

model.py   drawing data, defaults, view frames, standard scales, new-drawing layout
hlr_core.py  exact hidden-line projection with OCCT (OCP only, also runs in the worker process)
hlr.py     view computation: worker with a time limit, mesh-based fallback, cache, edge names
sheet.py   ISO 5457 sheet sizes, border, ISO 7200 title block (render items)
export.py  render list -> PDF / DXF / SVG / PNG
"""
