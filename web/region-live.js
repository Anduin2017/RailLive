'use strict';

const regionLive = (() => {
  const routingDebug = new URLSearchParams(location.search).get('debug') === 'routing';
  const id='region-trains', trailId='region-trails', layers=routingDebug
    ? ['region-count','region-label','region-heading','region-debug-fallback','region-dot']
    : ['region-count','region-label','region-heading','region-dot'];
  const trailLayers=['region-trails-core','region-trails-glow'];
  const status=document.querySelector('#region-status');

  let last='', focus, lastFocus, completeFrame, lastTrains=[];
  const runKey=(tripId,day)=>tripId+'/'+day;
  const empty=()=>({type:'FeatureCollection',features:[]});

  const trainSwitch=document.querySelector('#map-show-trains');
  const boardSwitch=document.querySelector('#map-departure-board');
  const badges=new Map();

  function syncBadges(groups,time) {
    for (const [station,badge] of badges) {
      if (!groups.has(station)) { badge.marker.remove(); badges.delete(station); }
    }
    for (const [station,calls] of groups) {
      calls.sort((a,b)=>Number(a.terminal)-Number(b.terminal) ||
        (a.terminal ? b.arrival-a.arrival : a.until-b.until) || a.key.localeCompare(b.key));
      let badge=badges.get(station);
      if (!badge) {
        const {name,coord}=calls[0];
        const root=el('div',null,null,'dwell-marker');
        root.dataset.station=station;
        root.setAttribute('role','group');
        root.setAttribute('aria-label',name+' \u00b7 \u5f85\u53d1\u4e0e\u521a\u7ec8\u5230\u5217\u8f66');
        root.onclick=e=>e.stopPropagation();
        const marker=new mapboxgl.Marker({element:root,anchor:'bottom-left',offset:[7,-30]}).setLngLat(coord).addTo(map);
        badge={root,marker,rows:new Map()};
        badges.set(station,badge);
      }
      const signature=calls.map(c=>c.key).join('|');
      if (signature!==badge.signature) {
        badge.signature=signature;
        const rows=new Map();
        calls.forEach((call,index)=>{
          const key=call.key;
          let row=badge.rows.get(key);
          if (!row) {
            const num = call.number || call.run.number;
            const button=action(badge.root,null,()=>showTrip(call.run.id,call.run.day,'region'),'dwell-badge');
            button.style.setProperty('--badge-ink',trainClasses[num[0]]?.[1] || ordinaryTrainColor);
            button.classList.toggle('terminal',call.terminal);
            button.title=call.terminal ? call.name+' \u00b7 '+liveTimeline.iso(call.arrival).slice(11,16)+' \u7ec8\u5230 \u00b7 \u5df2\u5230\u7ad9\u65f6\u957f' :
              call.name+' \u00b7 '+(call.run.origin ? '\u672c\u7ad9\u59cb\u53d1 \u00b7 ' : liveTimeline.iso(call.arrival).slice(11,16)+' \u5230 \u00b7 ')+
                liveTimeline.iso(call.until).slice(11,16)+' \u5f00';
            el('b',num,button);
            el('span','\u2013',button).setAttribute('aria-hidden','true');
            row={button,timer:el('time',null,button),call};
          }
          const at=badge.root.children[index];
          if (at!==row.button) badge.root.insertBefore(row.button,at || null);
          rows.set(key,row);
        });
        for (const [key,row] of badge.rows) if (!rows.has(key)) row.button.remove();
        badge.rows=rows;
        badge.second=null;
      }
      const second=Math.floor(time/1000);
      if (badge.second!==second) {
        badge.second=second;
        for (const row of badge.rows.values()) {
          const {terminal,arrival,until}=row.call;
          const seconds=terminal ? second-arrival/1000 : until/1000-second;
          const minutes=String(Math.floor(seconds/60)).padStart(2,'0');
          row.timer.textContent=minutes+':'+String(seconds%60).padStart(2,'0');
        }
      }
      for (const row of badge.rows.values()) {
        if (!row.call.terminal) continue;
        const remaining=row.call.until-time;
        const opacity=remaining<60000 ? String(remaining/60000) : '';
        if (row.button.style.opacity!==opacity) row.button.style.opacity=opacity;
      }
    }
  }

  function setStatus(message='') {
    status.hidden=!message;
    if (status.textContent!==message) status.textContent=message;
  }

  function reset(message='') {
    spaceTime.reset();

    if (map?.getSource(id)) {
      for (const layer of layers) if (map.getLayer(layer)) map.removeLayer(layer);
      map.removeSource(id);
    }
    if (map?.getSource(trailId)) {
      for (const layer of trailLayers) if (map.getLayer(layer)) map.removeLayer(layer);
      map.removeSource(trailId);
    }
    if (badges.size) syncBadges(new Map(),0);
    last='';
    completeFrame=null;
    lastTrains=[];
    if (typeof theaterMode !== 'undefined') theaterMode.onTrainsUpdated(0);
    if (routingDebug && typeof window.updateRoutingDebugViewport === 'function') window.updateRoutingDebugViewport(null);
    if (typeof gpsLocate !== 'undefined') gpsLocate.onTrainsUpdated();
    setStatus(message);
  }
  const trainFilters={
    'region-heading':['any',['==','parked',false],['==','parkedConsist',true]],
    'region-label':['has','label'],
    'region-dot':['any',['has','count'],['all',['==','parked',true],['!=','parkedConsist',true]]],
    ...(routingDebug ? {'region-debug-fallback':['all',['==','fallback',true],['==','parked',false],['!has','count'],['!has','car']]} : {})
  };
  function visibleFilter(layer) {
    const base=trainFilters[layer];
    if (!focus?.selected) return base;
    // These filters also apply to cached tiles while GeoJSON updates are in flight.
    return ['all',base,['any',['!=','id',focus.id],['!=','day',focus.day]]];
  }
  function setFocus(value) {
    const changed=focus?.selected!==value?.selected;
    focus=value;
    if (changed && map?.getSource(id)) {
      for (const layer of Object.keys(trainFilters)) if (map.getLayer(layer)) map.setFilter(layer,visibleFilter(layer));
    }
  }
  function source() {
    if (map.getSource(id)) return map.getSource(id);
    map.addSource(id,{type:'geojson',data:empty()});
    const before='trip-stop';
    map.addLayer({id:'region-dot',type:'circle',source:id,filter:visibleFilter('region-dot'),paint:{
      'circle-radius':['case',['has','count'],13,5],
      'circle-color':['case',['has','count'],'#17574e',trainClassStyle()],
      'circle-stroke-width':1.5,'circle-stroke-color':'#ffffff'}},before);
    const text={'text-font':['Noto Sans Regular'],'text-size':12};
    map.addLayer({id:'region-count',type:'symbol',source:id,filter:['has','count'],layout:{
      ...text,'text-field':['to-string',['get','count']],'text-allow-overlap':true},paint:{'text-color':'#ffffff'}},before);
    if (routingDebug) {
      map.addLayer({id:'region-debug-fallback',type:'circle',source:id,filter:visibleFilter('region-debug-fallback'),paint:{
        'circle-radius':11,'circle-color':'#ff00cc','circle-opacity':0.28,
        'circle-stroke-width':2.5,'circle-stroke-color':'#ff00cc'}},before);
    }
    map.addLayer({id:'region-heading',type:'symbol',source:id,filter:visibleFilter('region-heading'),layout:{
      'icon-image':['case',['==',['get','parked'],true],trainClassStyle(true,true),trainClassStyle(true,false)],
      'icon-allow-overlap':true,'icon-ignore-placement':true,
      'icon-rotate':['get','bearing'],'icon-rotation-alignment':'map'},paint:{
      'icon-opacity':['coalesce',['get','opacity'],1]}},before);
    map.addLayer({id:'region-label',type:'symbol',source:id,minzoom:8,filter:visibleFilter('region-label'),layout:{
      ...text,'symbol-sort-key':['case',['get','priority'],0,1],'text-field':['get','label'],
      ...regionTrainLabelPlacement,'text-max-width':24,'text-padding':3
    },paint:{'text-color':routingDebug ? ['case',['==',['get','fallback'],true],'#c0009a','#17343a'] : '#17343a',
      'text-halo-color':'white','text-halo-width':1.6,'text-opacity':['coalesce',['get','opacity'],1]}},map.getLayer('selected-train-caption') ? 'selected-train-caption' : stationSymbols.nameLayers[0]);
    if (!map.getSource(trailId)) {
      map.addSource(trailId,{type:'geojson',data:empty()});
      const dark=document.documentElement.dataset.theme==='dark';
      map.addLayer({id:'region-trails-glow',type:'line',source:trailId,
        layout:{'line-cap':'round','line-join':'round'},
        paint:{
          'line-color':trainClassStyle(),
          'line-width':['interpolate',['linear'],['zoom'],8,7,12,11,16,16],
          'line-blur':4.5,
          'line-opacity':['*',['coalesce',['get','opacity'],0.5],dark ? 0.68 : 0.42]
        }},'region-heading');
      map.addLayer({id:'region-trails-core',type:'line',source:trailId,
        layout:{'line-cap':'round','line-join':'round'},
        paint:{
          'line-color':dark ? '#fff7e6' : trainClassStyle(),
          'line-width':['interpolate',['linear'],['zoom'],8,1.5,12,2.4,16,3.6],
          'line-opacity':['*',['coalesce',['get','opacity'],0.7],0.88]
        }},'region-heading');
    }
    if (typeof themeControl !== 'undefined') themeControl.applyToMap(map);
    return map.getSource(id);
  }

  function bounds() {
    const b=map.getBounds();
    const points=[b.getWest(),b.getEast()].flatMap(x=>[b.getSouth(),b.getNorth()].map(y=>fromMapCoordinates(x,y)));
    return [Math.min(...points.map(p=>p[0])),Math.min(...points.map(p=>p[1])),
            Math.max(...points.map(p=>p[0])),Math.max(...points.map(p=>p[1]))];
  }
  function edgeKey(x,y,u,v) {
    // Static geometry stores geographic coordinates in ten-millionths of a degree.
    const a=Math.round(x*1e7), b=Math.round(y*1e7), c=Math.round(u*1e7), d=Math.round(v*1e7);
    return a<c || (a===c && b<=d) ? [a,b,c,d].join(',') : [c,d,a,b].join(',');
  }
  function routeEdges(geometry,legs) {
    const edges=new Set();
    for (const leg of legs || [[0,(geometry?.length || 0)-1]]) {
      if (!leg) continue;
      for (let i=leg[0]+1;i<=leg[1];i++) edges.add(edgeKey(...geometry[i-1],...geometry[i]));
    }
    return edges;
  }
  function runEndpointGeo(run,atSec) {
    const at=peerDistance(run.curve,atSec);
    if (at===null) return null;
    const pieces=run.pieces || (run.path?.length ? [run.path] : []);
    if (!pieces.length) return null;
    const piece=selectTrackPiece(pieces,at,at,at) || pieces[0];
    return samplePieceGeo(piece,at).geo;
  }
  function displayEndGeo(run,atEnd) {
    const pieces=run.pieces || (run.path?.length ? [run.path] : []);
    if (!pieces.length) return null;
    const piece=atEnd ? pieces[pieces.length-1] : pieces[0];
    const pt=atEnd ? piece[piece.length-1] : piece[0];
    return pt ? [pt[1],pt[2]] : null;
  }
  function locate(run,t,zoom=0,fadeInAt=null,fadeOutAt=null) {
    if (t<run.start || t>=run.end) return null;
    const at=peerDistance(run.curve,t);
    if (at===null) return null;
    const pieces=run.pieces || (run.path?.length ? [run.path] : []);
    if (!pieces.length) return null;
    const activeStop=run.stops.find(([,a,b])=>a<=t && t<b) || null;
    const parked=Boolean(activeStop);
    const parkedConsist=parked && zoom>=parkedConsistMinZoom;
    const departure=run.departures.findLast(([sec])=>sec<=t);
    const nextArrival=run.arrivals?.find(([sec])=>sec>t);
    const legStart=departure ? departure[1] : -Infinity;
    const legEnd=parked ? at : (Number.isFinite(nextArrival?.[2]) ? nextArrival[2] : Infinity);
    const project=boundedPieceCurve(pieces,at,legStart,legEnd);
    const baseCoord=departure ? platformExit(project,departure[1],departure[2] || (departure[3] && toMapCoordinates(departure[3])),at) : project;
    let coord=leftTrackCurve(baseCoord,run);
    if (!parked && zoom>=parkedConsistMinZoom && typeof stationYardSlots!=='undefined') {
      if (departure && Number.isFinite(departure[1]) && at-departure[1]<420) {
        coord=stationYardSlots.applyThroatEase(`${run.id}|${run.day}|dep:${Math.round(departure[0])}`,coord,at,departure[1]);
      }
      if (nextArrival && Number.isFinite(nextArrival[2]) && nextArrival[2]-at<420) {
        const arrStop=run.stops.find(([,a])=>Math.abs(a-nextArrival[0])<=2);
        const arrKey=arrStop ? `${run.id}|${run.day}|dep:${Math.round(arrStop[2])}` : `${run.id}|${run.day}|arr:${Math.round(nextArrival[0])}`;
        coord=stationYardSlots.applyThroatEase(arrKey,coord,at,nextArrival[2]);
      }
    }
    const coordinate=coord(at);
    const activePiece=project.piece || pieces[0];
    const {i}=samplePieceGeo(activePiece,at);
    const [,x,y]=activePiece[i],[,u,v]=activePiece[Math.min(i+1,activePiece.length-1)];
    const fallbackBearing=Math.atan2((u-x)*Math.cos(coordinate[1]*Math.PI/180),v-y)*180/Math.PI;
    const bearing=trackBearingAt(coord,at,30) ?? fallbackBearing;
    const departedAt=departure ? Math.max(run.start,departure[0]) : run.start;
    const arrivingAt=Number.isFinite(nextArrival?.[0]) ? Math.min(run.end,nextArrival[0]) : run.end;
    let opacity=1;
    if (!parked && zoom<parkedConsistMinZoom) {
      opacity=stationFadeOpacity(t,departedAt,arrivingAt);
    } else if (zoom>=parkedConsistMinZoom) {
      if (parked) {
        const discontIn=pieceSeamGapM(pieces,at)>seamlessPlatformGapM || (fadeInAt!==null && Math.abs(activeStop[1]-fadeInAt)<=1);
        const discontOut=fadeOutAt!==null && Math.abs(activeStop[2]-fadeOutAt)<=1;
        if (discontIn) opacity=Math.min(opacity,stationFadeOpacity(t,activeStop[1],Infinity));
        if (discontOut) opacity=Math.min(opacity,stationFadeOpacity(t,-Infinity,activeStop[2]));
      } else {
        if (Number.isFinite(legEnd) && pieceSeamGapM(pieces,legEnd)>seamlessPlatformGapM) {
          opacity=Math.min(opacity,stationFadeOpacity(t,-Infinity,arrivingAt));
        }
        if (fadeInAt!==null && Math.abs(departedAt-fadeInAt)<=1) {
          opacity=Math.min(opacity,stationFadeOpacity(t,departedAt,Infinity));
        }
      }
    }
    let speedKmh=null;
    if (!parked) {
      const a=peerDistance(run.curve,t-1), b=peerDistance(run.curve,t+1);
      if (a!==null && b!==null && b>=a) speedKmh=(b-a)*1.8;
    }
    const num=activeRunNumber(run,t);
    const visitKey=activeStop ? `${run.id}|${run.day}|dep:${Math.round(activeStop[2])}` : null;
    const dwellStartSec=activeStop ? Math.round(activeStop[1]) : 0;
    return {
      feature:{type:'Feature',geometry:{type:'Point',coordinates:coordinate},
        properties:{id:run.id,number:num,prefix:num[0],day:run.day,parked,parkedConsist,bearing,opacity,speedKmh,
          label:runLabel(run,t,parkedConsist ? activeStop : null),
          fallback:!run.osmRouted,singleTrack:Boolean(run.osmRouted && !run.directedTrack),
          priority:Boolean(focus?.edges?.has(edgeKey(x,y,u,v)))}},
      at,
      coord,
      visitKey,
      dwellStartSec,
      dwellRank:0,
      dwellRemaining:activeStop ? Math.max(0,activeStop[2]-t) : Infinity
    };
  }
  function locateStationCall(call,t) {
    const [,visibleFrom,visibleUntil,,position,gtfs]=call.stop;
    if (t<visibleFrom || t>=visibleUntil) return null;
    const {at,pieces}=call.pose;
    if (!pieces?.length) return null;
    const legStart=call.origin ? at : -Infinity;
    const legEnd=call.terminal ? at : Infinity;
    const project=boundedPieceCurve(pieces,at,legStart,legEnd);
    const baseCoord=call.origin ? platformExit(project,at,position || (gtfs && toMapCoordinates(gtfs)),at) : project;
    const coord=leftTrackCurve(baseCoord,call.pose);
    const coordinate=coord(at);
    const activePiece=project.piece || pieces[0];
    const {i}=samplePieceGeo(activePiece,at);
    const [,x,y]=activePiece[i],[,u,v]=activePiece[Math.min(i+1,activePiece.length-1)];
    const fallbackBearing=Math.atan2((u-x)*Math.cos(coordinate[1]*Math.PI/180),v-y)*180/Math.PI;
    const bearing=trackBearingAt(coord,at,30) ?? fallbackBearing;
    let opacity=1;
    if (call.origin) {
      opacity=stationFadeOpacity(t,visibleFrom,Infinity);
    } else {
      const rem=visibleUntil-t;
      if (rem<terminalFadeSeconds) opacity=Math.max(0,rem/terminalFadeSeconds);
    }
    const num=activeRunNumber(call,t);
    const clock=call.origin ? parkedClockText(Math.ceil(visibleUntil-t)) : parkedClockText(t-visibleFrom);
    const prefixText=call.origin ? '\u5f85\u59cb\u53d1 \u00b7 ' : '\u5df2\u7ec8\u5230 \u00b7 ';
    let label=num+'\n'+prefixText+clock;
    if (trainLabels.destination && call.destination) label+='\n--> '+call.destination;
    const visitKey=call.terminal
      ? `${call.id}|${call.day}|arr:${Math.round(visibleFrom)}`
      : `${call.id}|${call.day}|dep:${Math.round(visibleUntil)}`;
    return {
      feature:{type:'Feature',geometry:{type:'Point',coordinates:coordinate},
        properties:{id:call.id,number:num,prefix:num[0],day:call.day,parked:true,parkedConsist:true,
          bearing,opacity,speedKmh:0,label,fallback:!call.pose.osmRouted,
          singleTrack:Boolean(call.pose.osmRouted && !call.pose.directedTrack),priority:false}},
      at,
      coord,
      visitKey,
      dwellStartSec:Math.round(visibleFrom),
      dwellRank:call.terminal ? 1 : 0,
      dwellRemaining:call.terminal ? Math.max(0,t-visibleFrom) : Math.max(0,visibleUntil-t)
    };
  }
  function cluster(features, zoom) {
    if (zoom>=8) return features;
    const cells=new Map(), priority=[];
    const width=360*44/(512*2**Math.floor(zoom));
    for (const f of features) {
      if (f.properties.priority) { priority.push(f); continue; }
      const [x,y]=f.geometry.coordinates;
      const merc=Math.log(Math.tan(Math.PI/4+y*Math.PI/360))*180/Math.PI;
      const key=Math.floor(x/width)+'/'+Math.floor(merc/width);
      const cell=cells.get(key);
      if (cell) {cell.x+=x;cell.y+=y;cell.n++;}
      else cells.set(key,{x,y,n:1,f});
    }
    return [...cells.values()].map(c=>c.n===1?c.f:{
      type:'Feature',properties:{count:c.n},geometry:{type:'Point',coordinates:[c.x/c.n,c.y/c.n]}}).concat(priority);
  }

  function tick(time,force=false) {
    if (!map || !map.getLayer('trip-stop')) {reset();return;}
    if (trainSwitch && !trainSwitch.checked) {
      if (last!=='hidden') {reset('\u5df2\u9690\u85cf\u5217\u8f66');last='hidden';}
      return;
    }
    const zoom=map.getZoom(), b=bounds();
    if (zoom<5.5 || b[2]-b[0]>18 || b[3]-b[1]>13) {reset('\u653e\u5927\u53ef\u770b\u8f66\u6d41');return;}
    const rate=liveTimeline.playbackRate;
    const canvas=map.getCanvas();
    const dx=96*(b[2]-b[0])/Math.max(1,canvas.clientWidth);
    const dy=96*(b[3]-b[1])/Math.max(1,canvas.clientHeight);
    const entry=spaceTime.windowAt(time,[b[0]-dx,b[1]-dy,b[2]+dx,b[3]+dy],rate,()=>tick(liveTimeline.time()));
    const src=source();
    const trailsOn=typeof theaterMode !== 'undefined' && Boolean(theaterMode.lightTrails);
    const view=[zoom,...b,focus?.selected,boardSwitch.checked,trailsOn].join('/');
    let loading='';
    if (!entry?.complete) {
      loading=spaceTime.outdated ? '\u5730\u56fe\u6570\u636e\u5df2\u66f4\u65b0\uff0c\u8bf7\u5237\u65b0' : '\u8bfb\u53d6\u4e2d\u2026';
      // During a handoff the old curves end at the five-minute boundary.
      // Publishing a partial frame here makes still-running trains disappear.
      if (completeFrame && completeFrame.view===view &&
          Math.abs(time-completeFrame.time)<300000) {
        setStatus(loading+'\uff08\u6682\u663e '+liveTimeline.iso(completeFrame.time).slice(11,19)+'\uff09');
        last='waiting';
        return;
      }
      completeFrame=null;
      if (!entry) {
        if (last!=='empty') src.setData(empty());
        if (badges.size) syncBadges(new Map(),time);
        last='empty';
        setStatus(loading);
        return;
      }
    }
    const tag=[entry.key,time,view,loading].join('/');
    if (!force && tag===last && focus===lastFocus) return;
    lastFocus=focus;
    last=tag;
    const features=[], groups=new Map(), paths=new Map();
    const inView=trainViewport();
    function addCall(run,stop) {
      const [name,arrival,until,station,position,gtfs]=stop;
      const t=(time-run.midnight)/1000;
      if (t<arrival || t>=until) return false;
      if (!boardSwitch.checked) return true;
      const coord=position || (gtfs && toMapCoordinates(gtfs)) || ((run.pieces?.length || run.path?.length) && locate(run,t)?.feature.geometry.coordinates);
      if (!coord) return false;
      if (!groups.has(station)) groups.set(station,[]);
      const terminal=Boolean(run.terminal), number=activeRunNumber(run,t);
      groups.get(station).push({name,coord,run,number,terminal,key:[runKey(run.id,run.day),terminal,arrival,until,number].join('/'),
        arrival:run.midnight+arrival*1000,until:run.midnight+until*1000});
      return true;
    }
    const displaying=new Set();
    const profByKey=zoom>=parkedConsistMinZoom ? new Map(entry.runs.map(r=>[runKey(r.id,r.day),r])) : null;
    const fadeInAtByKey=new Map(), fadeOutAtByKey=new Map();
    if (zoom>=parkedConsistMinZoom && entry.display?.length) {
      for (const dRun of entry.display) {
        const dKey=runKey(dRun.id,dRun.day);
        const prof=profByKey?.get(dKey);
        if (!prof) continue;
        const endGeo=displayEndGeo(dRun,true), nextGeo=runEndpointGeo(prof,dRun.end);
        if (endGeo && nextGeo && geoDistM(endGeo,nextGeo)>seamlessPlatformGapM) fadeInAtByKey.set(dKey,dRun.end);
        const startGeo=displayEndGeo(dRun,false), prevGeo=runEndpointGeo(prof,dRun.start);
        if (startGeo && prevGeo && geoDistM(startGeo,prevGeo)>seamlessPlatformGapM) fadeOutAtByKey.set(dKey,dRun.start);
      }
    }
    for (const run of entry.display || []) {
      const sec=(time-run.midnight)/1000;
      const pose=displayMotion(run,sec);
      if (!pose) continue;
      const key=runKey(run.id,run.day);
      displaying.add(key);
      if (focus?.selected===key) continue;
      const curve=leftTrackCurve(pose.coord,run);
      const coord=curve(pose.at);
      if (zoom>=8 && !inView(coord)) continue;
      const bearing=trackBearingAt(curve,pose.at,30) ?? 0;
      let opacity=zoom>=parkedConsistMinZoom ? 1 : stationFadeOpacity(sec,run.start,run.end);
      if (zoom>=parkedConsistMinZoom) {
        if (fadeInAtByKey.get(key)===run.end) opacity=Math.min(opacity,stationFadeOpacity(sec,-Infinity,run.end));
        if (fadeOutAtByKey.get(key)===run.start) opacity=Math.min(opacity,stationFadeOpacity(sec,run.start,Infinity));
      }
      const num=activeRunNumber(run,sec);
      const head={type:'Feature',geometry:{type:'Point',coordinates:coord},properties:{
        id:run.id,day:run.day,number:num,prefix:num[0],parked:false,priority:false,bearing,opacity,
        fallback:!run.osmRouted,singleTrack:Boolean(run.osmRouted && !run.directedTrack),
        speedKmh:Number.isFinite(pose.speed) ? pose.speed : null,
        label:trainLabel(num,run.next,run.destination)}};
      features.push(head);
      paths.set(head,{at:pose.at,coord:curve});
    }
    const parkedCandidates=[], seenParked=new Set();
    if (zoom>=8) {
      for (const call of entry.stationCalls || []) {
        if (boardSwitch.checked) addCall(call,call.stop);
        if (zoom<parkedConsistMinZoom || (!call.origin && !call.terminal) || !call.pose) continue;
        const key=runKey(call.id,call.day);
        if (displaying.has(key) || focus?.selected===key || seenParked.has(key)) continue;
        const located=locateStationCall(call,(time-call.midnight)/1000);
        if (!located || !inView(located.feature.geometry.coordinates)) continue;
        seenParked.add(key);
        parkedCandidates.push(located);
      }
    }
    for (const run of entry.runs) {
      const key=runKey(run.id,run.day);
      const inDwell=zoom>=8 && run.stops.some(stop=>addCall(run,stop));
      if (inDwell && zoom<parkedConsistMinZoom) continue;
      if (displaying.has(key) || focus?.selected===key) continue;
      const located=locate(run,(time-run.midnight)/1000,zoom,fadeInAtByKey.get(key) ?? null,fadeOutAtByKey.get(key) ?? null);
      if (!located) continue;
      if (zoom>=8 && !inView(located.feature.geometry.coordinates)) continue;
      if (located.feature.properties.parkedConsist) {
        if (!seenParked.has(key)) {
          seenParked.add(key);
          parkedCandidates.push(located);
        }
      } else {
        features.push(located.feature);
        paths.set(located.feature,located);
      }
    }
    if (parkedCandidates.length) {
      parkedCandidates.sort((left,right)=>(left.dwellRank-right.dwellRank) ||
        (left.dwellRemaining-right.dwellRemaining) || left.feature.properties.id.localeCompare(right.feature.properties.id));
      let yardPoses=null;
      if (zoom>=parkedConsistMinZoom && typeof stationYardSlots!=='undefined') {
        const movingCoords=features.filter(f=>!f.properties.parked).map(f=>f.geometry.coordinates);
        const yardInputs=[];
        if (focus?.parkedPose?.visitKey) {
          yardInputs.push({
            visitKey:focus.parkedPose.visitKey,
            dwellStartSec:focus.parkedPose.dwellStartSec ?? 0,
            dwellRank:-1,
            dwellRemaining:0,
            origCoord:focus.parkedPose.coord,
            origBearing:focus.parkedPose.bearing,
            isSelected:true
          });
        }
        for (const item of parkedCandidates) {
          if (!item.visitKey) continue;
          yardInputs.push({
            visitKey:item.visitKey,
            dwellStartSec:item.dwellStartSec ?? 0,
            dwellRank:item.dwellRank,
            dwellRemaining:item.dwellRemaining,
            origCoord:item.feature.geometry.coordinates,
            origBearing:item.feature.properties.bearing,
            isSelected:false
          });
        }
        yardPoses=stationYardSlots.resolveFrame(yardInputs,movingCoords);
      }
      const placed=focus?.parkedPose ? [focus.parkedPose] : [];
      for (const item of parkedCandidates) {
        const assigned=yardPoses && item.visitKey ? yardPoses.get(item.visitKey) : null;
        if (assigned) {
          item.feature.geometry.coordinates=assigned.headCoord;
          item.feature.properties.bearing=assigned.bearing;
          item.feature.properties.yardTrackId=assigned.trackId;
          item.at=assigned.at;
          item.coord=assigned.coord;
        }
        const coord=item.feature.geometry.coordinates;
        const bearing=item.feature.properties.bearing;
        if (parkedTrackConflicts(placed,coord,bearing)) continue;
        placed.push({coord,bearing});
        features.push(item.feature);
        paths.set(item.feature,item);
      }
    }
    syncBadges(groups,time);
    const visible=cluster(features,zoom).flatMap(head=>{
      const pose=paths.get(head);
      if (!pose || (head.properties.parked && !head.properties.parkedConsist)) return [head];
      return trainCarriages(head,pose.at,pose.coord,-Infinity);
    });
    src.setData({type:'FeatureCollection',features:visible});
    const trailSrc=map.getSource(trailId);
    if (trailSrc) {
      if (trailsOn && zoom>=8 && typeof buildTrainLightTrailFeatures==='function') {
        const speedMul=Math.max(1,Math.abs(rate) || Number(document.querySelector('#live-speed')?.value) || 1);
        const trailFeatures=[];
        for (const head of features) {
          if (head.properties.parked) continue;
          const pose=paths.get(head);
          if (!pose) continue;
          const segs=buildTrainLightTrailFeatures(head,pose.at,pose.coord,speedMul,head.properties.speedKmh);
          for (const seg of segs) trailFeatures.push(seg);
        }
        trailSrc.setData({type:'FeatureCollection',features:trailFeatures});
      } else {
        trailSrc.setData(empty());
      }
    }
    lastTrains=features.map(f=>({
      id:f.properties.id,day:f.properties.day,number:f.properties.number,prefix:f.properties.prefix,
      coord:f.geometry.coordinates,bearing:f.properties.bearing,parked:Boolean(f.properties.parked),
      fallback:Boolean(f.properties.fallback),singleTrack:Boolean(f.properties.singleTrack),
      speedKmh:f.properties.speedKmh ?? null,label:f.properties.label
    }));
    if (typeof theaterMode !== 'undefined') theaterMode.onTrainsUpdated(lastTrains.length);
    if (routingDebug && typeof window.updateRoutingDebugViewport === 'function') {
      const moving=features.filter(f=>!f.properties.parked);
      const fb=moving.filter(f=>f.properties.fallback);
      const single=moving.filter(f=>f.properties.singleTrack);
      window.updateRoutingDebugViewport({
        total:moving.length,fallback:fb.length,single:single.length,
        sampleNumbers:fb.slice(0,5).map(f=>f.properties.number)
      });
    }
    if (typeof gpsLocate !== 'undefined') gpsLocate.onTrainsUpdated();
    if (entry.complete) completeFrame={view,time};
    const message=loading || (!entry.covered ? '\u8be5\u65e5\u65e0\u65f6\u523b\u8868' : (entry.extended ? '\u6309\u5feb\u7167\u672b\u671f\u56fe\u5b9a\u5468\u671f\u63a8\u6f14' : ''));
    setStatus(message);
  }
  function selectPoint(event) {
    if (!map.getLayer(layers[3])) return false;
    const hits=map.queryRenderedFeatures(event.point,{layers});
    const hit=hits.find(feature=>feature.layer.id==='region-heading') || hits[0];
    if (!hit) return false;
    if (hit.properties.count) map.easeTo({center:hit.geometry.coordinates,zoom:Math.min(8,map.getZoom()+1.5)});
    else {
      showTrip(hit.properties.id,hit.properties.day,'region');
    }
    return true;
  }
  function syncTrailTheme() {
    if (!map) return;
    const dark=document.documentElement.dataset.theme==='dark';
    if (map.getLayer('region-trails-glow')) {
      map.setPaintProperty('region-trails-glow','line-opacity',['*',['coalesce',['get','opacity'],0.5],dark ? 0.68 : 0.42]);
    }
    if (map.getLayer('region-trails-core')) {
      map.setPaintProperty('region-trails-core','line-color',dark ? '#fff7e6' : trainClassStyle());
    }
  }
  new MutationObserver(syncTrailTheme).observe(document.documentElement,{attributes:true,attributeFilter:['data-theme']});
  return {tick,selectPoint,runKey,routeEdges,setFocus,activeTrains:()=>lastTrains};
})();
