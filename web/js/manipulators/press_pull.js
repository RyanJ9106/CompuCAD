// Press Pull: distance arrow on the first picked face, along its normal.
export default function pressPullManipulator(app, d) {
  const f = d.f;
  const op = f.operation || '';
  return {
    frame: app.faceFrame(f.faces && f.faces.items),
    value: app.evalExpr(f.distance),
    isCut: (v) => op === 'cut' || (!op && v < 0),
  };
}
