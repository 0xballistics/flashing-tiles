// Runs the reader away from the page, so the page never freezes.
let R, cvReady;
const ready = (async () => {
  importScripts("opencv.js", "reader.js");
  cvReady = self.cv;
  if (!cvReady.Mat) await new Promise(ok => cvReady.onRuntimeInitialized = ok);
  R = reader(cvReady);
})();
ready.then(() => postMessage({ ready: true }), e => postMessage({ failed: String(e) }));

onmessage = async ({ data: { id, job, pixels, w, h, colours } }) => {
  let img, out;
  try {
    await ready;
    const cv = cvReady, t = performance.now();
    img = cv.matFromImageData({ data: new Uint8ClampedArray(pixels), width: w, height: h });
    out = R[job](img, colours);
    const { flat, ...rest } = out, n = 8 * SQUARE * SCALE, roi = flat.roi(new cv.Rect(LEFT * SCALE, Math.floor(TOP * SCALE), n, n)), cut = new cv.Mat();
    roi.copyTo(cut);
    const picture = new Uint8ClampedArray(cut.data).buffer; roi.delete(); cut.delete();
    postMessage({ id, ...rest, size: n, picture, ms: Math.round(performance.now() - t) }, [picture]);
  } catch (e) { postMessage({ id, error: e instanceof CannotRead ? e.message : "The reader stopped. Try another photo." }); if (!(e instanceof CannotRead)) console.error(e); }
  finally { img?.delete(); out?.flat?.delete(); }
};
