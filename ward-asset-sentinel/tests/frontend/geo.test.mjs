import assert from "node:assert/strict";
import test from "node:test";
import {
  DEFAULT_OSM_ATTRIBUTION,
  DEFAULT_OSM_TILE_URL,
  DEFAULT_PROJECT_VIEWPORT,
  buildSafePopupNode,
  chooseInitialViewport,
  computeAllBounds,
  getCoordinateProvenance,
  isLeafletMapReady,
  isValidCoordPair,
  normalizeCoordPair,
  parseValidCoord,
  reduceTileState,
  safeInvalidateMapSize,
  safeTeardownLeafletMap,
} from "../../frontend/src/geo.js";

test("strict coordinate validation rejects null, empty, sentinel (0,0), and out-of-range values", () => {
  assert.equal(isValidCoordPair(null, 77.5), false);
  assert.equal(isValidCoordPair(12.97, undefined), false);
  assert.equal(isValidCoordPair("", "77.59"), false);
  assert.equal(isValidCoordPair("   ", 77.59), false);
  assert.equal(isValidCoordPair(true, 77.59), false);
  assert.equal(isValidCoordPair(false, 77.59), false);
  assert.equal(isValidCoordPair("abc", 77.59), false);
  assert.equal(isValidCoordPair(Number.NaN, 77.59), false);
  assert.equal(isValidCoordPair(Number.POSITIVE_INFINITY, 77.59), false);
  assert.equal(isValidCoordPair(90.0001, 77.59), false);
  assert.equal(isValidCoordPair(-90.0001, 77.59), false);
  assert.equal(isValidCoordPair(12.97, 180.0001), false);
  assert.equal(isValidCoordPair(12.97, -180.0001), false);

  // (0, 0) missing-location sentinel rejected
  assert.equal(isValidCoordPair(0, 0), false);
  assert.equal(isValidCoordPair("0", "0"), false);

  // Zero on only one axis is geographically valid
  assert.equal(isValidCoordPair(0, 77.59), true);
  assert.equal(parseValidCoord("12.97536", 90), 12.97536);

  // Exact precision preserved without rounding
  const norm = normalizeCoordPair(17.809074499999998, 83.36165425);
  assert.deepEqual(norm, { lat: 17.809074499999998, lng: 83.36165425 });
});

test("coordinate provenance distinguishes citizen complaint GPS from synthetic assets", () => {
  const gps = getCoordinateProvenance({ provenance: "complaint_gps" });
  assert.equal(gps.isSynthetic, false);
  assert.equal(gps.label, "Complaint GPS");

  const pin = getCoordinateProvenance({ provenance: "picked_pin" });
  assert.equal(pin.isSynthetic, false);

  const asset = getCoordinateProvenance({ provenance: "synthetic_asset" });
  assert.equal(asset.isSynthetic, true);
  assert.match(asset.label, /Synthetic/i);

  const job = getCoordinateProvenance({ provenance: "inherited_asset" });
  assert.equal(job.isSynthetic, true);
  assert.match(job.label, /Inherited/i);
});

test("chooseInitialViewport focuses primary cluster on multi-region split and Fit All keeps full bounds", () => {
  const emptyVp = chooseInitialViewport([]);
  assert.equal(emptyVp.mode, "default");
  assert.deepEqual(emptyVp.center, DEFAULT_PROJECT_VIEWPORT.center);

  const singleVp = chooseInitialViewport([{ lat: 12.975, lng: 77.595 }]);
  assert.equal(singleVp.mode, "single");
  assert.equal(singleVp.zoom, 15);

  const mixed = [
    { id: "C-11", lat: 17.8090745, lng: 83.36165425 }, // Visakhapatnam outlier
    { id: "C-12", lat: 12.97536, lng: 77.595552 },    // Bengaluru cluster
    { id: "C-13", lat: 12.972207, lng: 77.596783 },   // Bengaluru cluster
  ];
  const splitVp = chooseInitialViewport(mixed);
  assert.equal(splitVp.hasRegionalSplit, true);
  assert.equal(splitVp.clusterCount, 2);
  // Bounds exclude Visakhapatnam outlier (17.8 N) so initial map opens at ward zoom in Bengaluru
  assert.ok(splitVp.bounds[1][0] < 13.1);

  const allBounds = computeAllBounds(mixed);
  assert.deepEqual(allBounds, [
    [12.972207, 77.595552],
    [17.8090745, 83.36165425],
  ]);
});

test("tile error and retry state machine transitions cleanly without cache-busting OSM URLs", () => {
  assert.equal(DEFAULT_OSM_TILE_URL, "https://tile.openstreetmap.org/{z}/{x}/{y}.png");
  assert.ok(!DEFAULT_OSM_TILE_URL.includes("?"));
  assert.match(DEFAULT_OSM_ATTRIBUTION, /OpenStreetMap contributors/);

  let state = { loading: true, errors: 0, hasError: false };
  state = reduceTileState(state, "tileerror");
  state = reduceTileState(state, "tileerror");
  assert.equal(state.hasError, true);
  assert.equal(state.errors, 2);

  state = reduceTileState(state, "retry");
  assert.equal(state.hasError, false);
  assert.equal(state.errors, 0);
  assert.equal(state.loading, true);

  state = reduceTileState(state, "tileerror");
  assert.equal(state.hasError, true);
  state = reduceTileState(state, "tileload");
  assert.equal(state.hasError, false);
  assert.equal(state.errors, 0);
});

test("buildSafePopupNode uses textContent and never injects raw HTML tags", () => {
  function makeMockNode(tag) {
    return {
      tagName: tag,
      className: "",
      children: [],
      _text: "",
      set textContent(v) {
        this._text = String(v);
      },
      get textContent() {
        return this._text;
      },
      appendChild(child) {
        this.children.push(child);
      },
    };
  }
  const fakeDoc = { createElement: (t) => makeMockNode(t) };
  const malicious = '<script>alert("xss")</script>';
  const node = buildSafePopupNode(
    {
      name: malicious,
      place: "<img src=x onerror=alert(1)>",
      statusLabel: "Received",
      lat: 12.97536,
      lng: 77.595552,
      provenance: "complaint_gps",
    },
    fakeDoc,
  );
  assert.equal(node.children.length, 5);
  assert.equal(node.children[0].textContent, malicious);
  assert.equal(node.children[0].children.length, 0);
  assert.equal(node.children[4].textContent, "Source: Complaint GPS");
});

test("safeInvalidateMapSize and safeTeardownLeafletMap prevent post-unmount _leaflet_pos crashes across rapid tab switches", () => {
  const mkMap = (width = 640, height = 360) => {
    const map = {
      _loaded: true,
      _mapPane: { _leaflet_pos: { x: 0, y: 0 } },
      _container: { isConnected: true, clientWidth: width, clientHeight: height },
      _animatingZoom: true,
      _resizeRequest: 42,
      stopCalls: 0,
      panStopCalls: 0,
      removeCalls: 0,
      invalidateCalls: 0,
      _panAnim: { stop() { map.panStopCalls += 1; } },
      stop() { map.stopCalls += 1; },
      closePopup() {},
      off() {},
      invalidateSize() {
        if (!map._mapPane) throw new TypeError("Cannot read properties of undefined (reading '_leaflet_pos')");
        map.invalidateCalls += 1;
      },
      remove() {
        delete map._mapPane;
        map.removeCalls += 1;
      },
    };
    return map;
  };

  // Rapid 5x mount -> animate -> resize -> unmount -> late rAF cycles
  for (let i = 0; i < 5; i += 1) {
    const map = mkMap(640, 360);
    const host = map._container;
    const cancelled = [];
    let disconnected = false;
    const ro = { disconnect() { disconnected = true; } };
    const tileLayer = { offCalls: 0, off() { this.offCalls += 1; } };
    const markersLayer = { cleared: false, clearLayers() { this.cleared = true; } };

    assert.equal(isLeafletMapReady(map, host), true);
    assert.equal(safeInvalidateMapSize(map, host), true);
    assert.equal(map.invalidateCalls, 1);

    // Simulate zero-dimension collapse during CSS layout transition
    host.clientWidth = 0;
    assert.equal(safeInvalidateMapSize(map, host), false);
    host.clientWidth = 640;

    const didTearDown = safeTeardownLeafletMap({
      map,
      tileLayer,
      markersLayer,
      resizeObserver: ro,
      rafIds: [77, 88],
      cancelFrame: (id) => cancelled.push(id),
    });
    assert.equal(didTearDown, true);
    assert.equal(map._animatingZoom, false);
    assert.equal(map.stopCalls, 1);
    assert.equal(map.panStopCalls, 1);
    assert.equal(map.removeCalls, 1);
    assert.equal(tileLayer.offCalls, 1);
    assert.equal(markersLayer.cleared, true);
    assert.equal(disconnected, true);
    assert.deepEqual(cancelled, [77, 88, 42]);

    // Late ResizeObserver / rAF callback after map.remove() must NOT throw on _mapPane._leaflet_pos
    host.isConnected = false;
    assert.equal(isLeafletMapReady(map, host), false);
    assert.equal(safeInvalidateMapSize(map, host), false);

    // Idempotent second teardown call is a safe no-op
    assert.equal(safeTeardownLeafletMap({ map }), false);
    assert.equal(map.removeCalls, 1);
  }
});
