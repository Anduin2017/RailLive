// Build compact time/distance samples from the same function used by the map.
const fs = require('node:fs');
const readline = require('node:readline');
const vm = require('node:vm');
const env = {
  timetableSeconds: value => value ? value.split(':').reduce((n, x) => n * 60 + Number(x), 0) : null,
  hasPosition: stop => Number.isFinite(stop.lon) && Number.isFinite(stop.lat) && (!stop.coordinateQuality || stop.coordinateQuality === 'reference'),
  fromMapCoordinates: (x,y) => {
    const a=1.016121734,b=-0.000001181,c=0.000002243,d=1.012303160;
    const dx=x+5.130512189, dy=y-1.104685380, det=a*d-b*c;
    const lon=(d*dx-b*dy)/det, lat=(a*dy-c*dx)/det;
    if (lon < 72.004 || lon > 137.8347 || lat < 0.8293 || lat > 55.8271) return [lon, lat];
    const axis=6378245.0, ee=0.00669342162296594323, px=lon-105.0, py=lat-35.0;
    let dlat=-100.0+2.0*px+3.0*py+0.2*py*py+0.1*px*py+0.2*Math.sqrt(Math.abs(px));
    dlat+=(20.0*Math.sin(6.0*px*Math.PI)+20.0*Math.sin(2.0*px*Math.PI))*2.0/3.0;
    dlat+=(20.0*Math.sin(py*Math.PI)+40.0*Math.sin(py/3.0*Math.PI))*2.0/3.0;
    dlat+=(160.0*Math.sin(py/12.0*Math.PI)+320.0*Math.sin(py*Math.PI/30.0))*2.0/3.0;
    let dlon=300.0+px+2.0*py+0.1*px*px+0.1*px*py+0.1*Math.sqrt(Math.abs(px));
    dlon+=(20.0*Math.sin(6.0*px*Math.PI)+20.0*Math.sin(2.0*px*Math.PI))*2.0/3.0;
    dlon+=(20.0*Math.sin(px*Math.PI)+40.0*Math.sin(px/3.0*Math.PI))*2.0/3.0;
    dlon+=(150.0*Math.sin(px/12.0*Math.PI)+300.0*Math.sin(px/30.0*Math.PI))*2.0/3.0;
    const rad=lat*Math.PI/180.0, magic=1.0-ee*Math.sin(rad)**2, sqrtm=Math.sqrt(magic);
    dlat=(dlat*180.0)/((axis*(1.0-ee))/(magic*sqrtm)*Math.PI);
    dlon=(dlon*180.0)/(axis/sqrtm*Math.cos(rad)*Math.PI);
    return [lon+dlon, lat+dlat];
  }
};
vm.runInNewContext(fs.readFileSync(__dirname+'/train-motion.js','utf8'),env);
(async () => {
  for await (const row of readline.createInterface({input:process.stdin})) {
    const trip = JSON.parse(row);
    trip.matchedPath = env.matchTrainPath(trip);
    const model = env.makeTrainMotion(trip);
    if (!model || model.reason) {
      process.stdout.write('[[],[],[]]\n');
      continue;
    }
    const knots=[], legMetrics=[];
    for (const [i,s] of trip.matchedPath.stops.entries()) {
      const next=trip.matchedPath.stops[i+1];
      knots.push([s.arrival,s.at===null ? null : Math.round(s.at)]);
      knots.push([s.departure,s.at===null ? null : Math.round(s.at)]);
      if (!next || next.arrival<=s.departure) continue;
      const mid=model.state((s.departure+next.arrival)/2);
      if (!mid?.leg) { knots.push([(s.departure+next.arrival)/2,null]); continue; }
      legMetrics.push([i,mid.leg.distance,mid.leg.peakKmh]);
      // Fine sampling at either end preserves acceleration and precise dwell boundaries.
      for(let t=s.departure+5;t<next.arrival;t+=Math.min(t-s.departure<300 || next.arrival-t<300 ? 5:20,next.arrival-t)) {
        knots.push([t,Math.round(mid.leg.sample(t-s.departure).at)]);
      }
    }
    process.stdout.write(JSON.stringify([knots,trip.matchedPath.stops.map(s=>s.at===null?null:Math.round(s.at)),legMetrics])+'\n');
  }
})();
