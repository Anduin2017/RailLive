'use strict';

const coordinateFit = {
  // Linear calibration from inverted-GCJ-02 to CNRail's shifted/scaled vector-tile grid,
  // fitted against 2,877 shared stations (GTFS is pure WGS-84; CNRail applies inverse GCJ-02 + linear fit).
  xx: 1.016121734, xy: -0.000001181, x0: -5.130512189,
  yx: 0.000002243, yy: 1.012303160, y0: 1.104685380
};

function inGcj02Bounds(lon, lat) {
  return lon >= 72.004 && lon <= 137.8347 && lat >= 0.8293 && lat <= 55.8271;
}

function wgs84ToGcj02([lon, lat]) {
  if (!inGcj02Bounds(lon, lat)) return [lon, lat];
  const a = 6378245.0, ee = 0.006693421622965943;
  const x = lon - 105.0, y = lat - 35.0;
  let dlat = -100.0 + 2.0 * x + 3.0 * y + 0.2 * y * y + 0.1 * x * y + 0.2 * Math.sqrt(Math.abs(x));
  dlat += (20.0 * Math.sin(6.0 * x * Math.PI) + 20.0 * Math.sin(2.0 * x * Math.PI)) * 2.0 / 3.0;
  dlat += (20.0 * Math.sin(y * Math.PI) + 40.0 * Math.sin(y / 3.0 * Math.PI)) * 2.0 / 3.0;
  dlat += (160.0 * Math.sin(y / 12.0 * Math.PI) + 320.0 * Math.sin(y * Math.PI / 30.0)) * 2.0 / 3.0;
  let dlon = 300.0 + x + 2.0 * y + 0.1 * x * x + 0.1 * x * y + 0.1 * Math.sqrt(Math.abs(x));
  dlon += (20.0 * Math.sin(6.0 * x * Math.PI) + 20.0 * Math.sin(2.0 * x * Math.PI)) * 2.0 / 3.0;
  dlon += (20.0 * Math.sin(x * Math.PI) + 40.0 * Math.sin(x / 3.0 * Math.PI)) * 2.0 / 3.0;
  dlon += (150.0 * Math.sin(x / 12.0 * Math.PI) + 300.0 * Math.sin(x / 30.0 * Math.PI)) * 2.0 / 3.0;
  const radlat = lat * Math.PI / 180.0;
  const magic = 1.0 - ee * Math.sin(radlat) ** 2;
  const sqrtm = Math.sqrt(magic);
  dlat = (dlat * 180.0) / ((a * (1.0 - ee)) / (magic * sqrtm) * Math.PI);
  dlon = (dlon * 180.0) / (a / sqrtm * Math.cos(radlat) * Math.PI);
  return [lon + dlon, lat + dlat];
}

function gcj02ToWgs84([lon, lat]) {
  if (!inGcj02Bounds(lon, lat)) return [lon, lat];
  let wl = lon, wb = lat;
  for (let i = 0; i < 4; i++) {
    const [gl, gb] = wgs84ToGcj02([wl, wb]);
    wl += lon - gl;
    wb += lat - gb;
  }
  return [wl, wb];
}

function wgs84ToMap([lon, lat]) {
  const {xx, xy, x0, yx, yy, y0} = coordinateFit;
  return [xx * lon + xy * lat + x0, yx * lon + yy * lat + y0];
}

function mapToWgs84(lon, lat) {
  const {xx, xy, x0, yx, yy, y0} = coordinateFit;
  const determinant = xx * yy - xy * yx;
  return [(yy * (lon - x0) - xy * (lat - y0)) / determinant,
          (xx * (lat - y0) - yx * (lon - x0)) / determinant];
}

function toMapCoordinates(coord) {
  // GTFS, OpenRailwayMap, and EOX Satellite are WGS-84; CNRail tiles sit on a linearly shifted/scaled inverted-GCJ-02 grid.
  return wgs84ToMap(gcj02ToWgs84(coord));
}

function fromMapCoordinates(lon, lat) {
  return wgs84ToGcj02(mapToWgs84(lon, lat));
}

const eoxService = 'https://tiles.maps.eox.at/wms?';
const eoxTiles = eoxService + 'SERVICE=WMS&VERSION=1.1.1&REQUEST=GetMap&LAYERS=s2cloudless_3857'
  + '&STYLES=&SRS=EPSG:3857&FORMAT=image/jpeg&WIDTH=256&HEIGHT=256&BBOX={bbox-epsg-3857}';
const mercatorRadius = 6378137;
const radians = Math.PI / 180;

function alignSatelliteRequest(url) {
  if (!url.startsWith(eoxService)) return {url};
  const request = new URL(url);
  const bbox = request.searchParams.get('BBOX')?.split(',').map(Number);
  if (!bbox || bbox.length !== 4 || !bbox.every(Number.isFinite)) return {url};
  function reproject(x, y) {
    const [lon, lat] = fromMapCoordinates(x / mercatorRadius / radians,
      Math.atan(Math.sinh(y / mercatorRadius)) / radians);
    return [mercatorRadius * lon * radians,
      mercatorRadius * Math.asinh(Math.tan(lat * radians))];
  }
  const [west, south, east, north] = bbox;
  request.searchParams.set('BBOX', [...reproject(west, south), ...reproject(east, north)]
    .map(value => value.toFixed(2)).join(','));
  return {url: request.href};
}

if (typeof module !== 'undefined' && module.exports) {
  module.exports = {
    coordinateFit,
    inGcj02Bounds,
    wgs84ToGcj02,
    gcj02ToWgs84,
    wgs84ToMap,
    mapToWgs84,
    toMapCoordinates,
    fromMapCoordinates,
    alignSatelliteRequest
  };
}
