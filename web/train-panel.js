'use strict';

function scheduledStopTimes(stop, terminal) {
  const arrival = timetableSeconds(stop.arrival), departure = timetableSeconds(stop.departure);
  const invalid = !terminal && arrival !== null && departure !== null && arrival > departure;
  return {arrival: invalid ? null : arrival, departure};
}

function activeTrainNumber(trip, calls, sec) {
  if (!trip.numbers?.length) return trip.number;
  let current = calls[0]?.trainNumber || trip.number;
  for (let i = 0; i < calls.length; i++) {
    const stop = calls[i];
    const at = i === 0 ? stop.depart : (stop.arrive ?? stop.depart);
    if (at !== null && sec >= at && stop.trainNumber) current = stop.trainNumber;
  }
  return current;
}

function trainMotionView(trip, host, runPicker) {
  let markerSource, model, position, lastCaption, lastParked, lastZoom, run, lastAt, lastSecond;
  let lastLeg, departureAt, captionSecond, captionSpeed, captionNumber;
  let cameraMode='static', heading, previousView, lastTrack;
  host.className='journey';
  const calls=trip.stops.map((stop,index)=>{
    const {arrival, departure} = scheduledStopTimes(stop, index === trip.stops.length - 1);
    return {...stop, arrive: arrival, depart: departure};
  });
  const routeLabel=[trip.origin || calls[0]?.name, trip.destination || calls.at(-1)?.name]
    .filter(Boolean).join(' --> ');
  const hero=el('section',null,host,'journey-hero');
  host.insertBefore(hero,runPicker);
  const details=el('div',null,host);
  hero.hidden=details.hidden=true;
  const header=el('div',null,hero,'journey-header');
  const stateLabel=el('strong',null,header);
  const cameras=el('div',null,header,'journey-cameras');
  const follow=action(cameras,'跟随',()=>changeCamera(cameraMode==='map' ? 'static' : 'map'));
  const navigation=action(cameras,'列车视角',()=>changeCamera(cameraMode==='navigation' ? 'static' : 'navigation'));
  const jump=action(cameras,'跳到始发',()=>liveTimeline.jump(run.start));
  function placeCamera(options={}) {
    if (!position) return;
    if (cameraMode==='navigation') {
      map.easeTo({...options,center:position,bearing:heading,
        offset:[0,map.getCanvas().clientHeight*.15],duration:0});
    } else if (cameraMode==='map') {
      const shift = mobileFocusShift();
      if (shift) map.easeTo({...options,center:position,offset:[0,-shift],duration:0});
      else map.jumpTo({...options,center:position});
    }
  }

  function detachCamera() {
    if (cameraMode==='navigation') changeCamera('detached');
    else if (cameraMode==='map') changeCamera('static');
  }

  function changeCamera(mode) {
    if (mode===cameraMode || ((mode==='map' || mode==='navigation') && !position)) return;
    const wasNavigation=cameraMode==='navigation' || cameraMode==='detached';
    const enteringNavigation=mode==='navigation' && !wasNavigation;
    if (enteringNavigation) previousView={pitch:map.getPitch(),bearing:map.getBearing()};
    map.off('dragstart',detachCamera);
    map.off('resize',onResize);
    cameraMode=mode;
    follow.setAttribute('aria-pressed',mode==='map');
    navigation.setAttribute('aria-pressed',mode==='navigation');
    navigation.textContent=mode==='detached' ? '继续列车视角' : '列车视角';
    if (mode==='map' || mode==='navigation') {
      if (typeof gpsLocate !== 'undefined') gpsLocate.unlockFollow();
      map.on('dragstart',detachCamera);
      map.on('resize',onResize);
    }
    if (mode==='navigation') {
      if (matchMedia('(max-width:680px)').matches) {
        setPanelWindow('closed');
        sidebarToggle.focus({preventScroll:true});
      }
      placeCamera({pitch:60,zoom:enteringNavigation ? Math.max(13,map.getZoom()) : map.getZoom()});
    } else if (mode==='map') {
      placeCamera({...previousView,pitch:0});
    } else if (mode==='static' && wasNavigation) {
      map.jumpTo(previousView);
    }
    if (mode==='map' || mode==='static') previousView=null;
  }
  function onResize() { placeCamera(); }
  follow.setAttribute('aria-pressed','false');
  navigation.setAttribute('aria-pressed','false');
  const speedBox=el('div',null,hero,'journey-speed');
  const speed=el('b',null,speedBox);
  el('span','km/h · 推算速度',speedBox);
  const info=el('div',null,hero,'journey-arrival');
  const target=el('div',null,info), eta=el('div',null,info);
  const targetLabel=el('small',null,target), targetName=el('strong',null,target);
  const etaLabel=el('small',null,eta), etaValue=el('strong',null,eta);
  const note=el('small',null,hero,'journey-note');
  const gpsNote=el('small',null,hero,'journey-gps');
  gpsNote.hidden=true;
  function syncGpsNote() {
    const text=typeof gpsLocate !== 'undefined' && run
      ? gpsLocate.selectedTrainBadge(trip.id, run.serviceDate)
      : '';
    gpsNote.textContent=text;
    gpsNote.hidden=!text;
  }
  const unsubscribeGps=typeof gpsLocate !== 'undefined' ? gpsLocate.onUpdate(syncGpsNote) : null;
  const plan=el('section',null,details,'journey-plan');
  const planHeading=el('div',null,plan,'journey-header');
  el('h3','全程停站',planHeading);
  const remaining=el('span',null,planHeading);
  const track=el('div',null,plan,'journey-track');
  track.setAttribute('role','progressbar');
  track.setAttribute('aria-label','计划行程时间进度');
  const ends=el('div',null,plan,'journey-ends');
  el('span',trip.origin,ends);
  el('span',trip.destination,ends);
  const list=el('ol',null,plan,'journey-stops');
  const first=calls[0]?.depart, end=calls.at(-1)?.arrive;
  const fraction=t=>Math.max(0,Math.min(1,(t-first)/(end-first || 1)));
  const rows=calls.map((stop,i)=>{
    const at=i===0 ? stop.depart : stop.arrive;
    if (at!==null && first!==null && end!==null) {
      const dot=el('i',null,track);
      dot.style.left=fraction(at)*100+'%';
      dot.title=stop.name+' · '+showTime(i===0 ? stop.departure : stop.arrival);
    }
    const row=el('li',null,list);
    const scheduled=el('time',null,row);
    const stationCell=el('div',null,row,'journey-stop-name');
    action(stationCell,stop.name,()=>showStation(stop.id));
    const prev=calls[i-1];
    if (stop.trainNumber && prev?.trainNumber && stop.trainNumber !== prev.trainNumber) {
      el('small',`改 ${stop.trainNumber}`,stationCell,'train-number-change');
    }
    const countdown=el('span',null,row);
    return {row,scheduled,countdown};
  });

  function duration(seconds) {
    if (!Number.isFinite(seconds)) return '—';
    seconds=Math.max(0,Math.floor(seconds));
    const h=Math.floor(seconds/3600);
    const pad=n=>String(n).padStart(2,'0');
    return (h?h+':':'')+pad(Math.floor(seconds/60)%60)+':'+pad(seconds%60);
  }

  function trackSourceLabel(sample) {
    if (!sample) return '';
    if (sample.display) {
      const base=sample.display.kind || '推测径路';
      if (sample.display.osmRouted) return base+(sample.display.directedTrack ? ' · OSM双线' : ' · OSM单线');
      return base+' · 底图回退';
    }
    const meta=model?.path?.flagsAt?.(sample.at) || trip;
    const prefix=sample.line?.name ? sample.line.name+' · ' : '';
    if (meta?.osmRouted) return prefix+(meta.directedTrack ? 'OSM双线' : 'OSM单线');
    return prefix+(trip.inferredLegs ? '推算回退' : 'GTFS回退');
  }

  function updateJourney(t,sample) {
    const sec=Math.floor((t-run.serviceMidnight)/1000);
    if (sec===lastSecond) return;
    lastSecond=sec;
    const waiting=t<run.start, finished=t>=run.end;
    const parked=calls.find(s=>s.arrive!==null && s.depart!==null && s.arrive<=sec && sec<s.depart);
    const next=calls.find((s,i)=>i>0 && s.arrive!==null && s.arrive>sec);
    const origin=calls[0], destination=calls.at(-1);
    stateLabel.textContent=waiting ? '等待始发' : finished ? '已终到' : parked ? '停靠 · '+parked.name : '运行中';
    speed.textContent=waiting || finished ? '—' : parked ? '0' : sample ? Math.round(sample.speed) : '—';
    targetLabel.textContent=waiting ? '始发站' : finished ? '终到站' : '下一站';
    targetName.textContent=(waiting ? origin : finished ? destination : next)?.name || '—';
    etaLabel.textContent=waiting || parked ? '距发车' : finished ? '终到时间' : '距到站';
    const event=waiting ? origin.depart : parked ? parked.depart : next?.arrive;
    etaValue.textContent=finished ? showTime(destination.arrival) : event==null ? '—' : duration(event-sec);
    note.textContent=parked ? parked.name+' '+showTime(parked.departure)+' 开' :
      sample ? trackSourceLabel(sample) : (!waiting && !finished ? '本区间仅展示计划时刻' : '');
    note.hidden=!note.textContent;
    syncGpsNote();
    const percent=fraction(sec)*100;
    track.style.setProperty('--done',percent+'%');
    track.setAttribute('aria-valuenow',Math.round(percent));
    const today=liveTimeline.iso(t).slice(0,10);
    calls.forEach((stop,i)=>{
      const {row,scheduled,countdown}=rows[i];
      const departed=stop!==destination && stop.depart!==null && sec>=stop.depart;
      const atTerminus=finished && stop===destination;
      const departure=i===0 || stop===parked || departed;
      const stopEvent=departure ? stop.depart : stop.arrive;
      const upcoming=waiting ? i===0 : stop===next;
      const state=stop===parked ? 'parked' : departed || atTerminus ? 'past' : upcoming ? 'upcoming' : 'future';
      if (row.className!==state) row.className=state;
      const clock=stopEvent===null ? null : liveTimeline.iso(run.serviceMidnight+stopEvent*1000);
      const time=clock ? (clock.slice(0,10)===today?'':clock.slice(5,10)+' ')+clock.slice(11,16) : '—';
      if (scheduled.textContent!==time) scheduled.textContent=time;
      let status;
      if (atTerminus) status='已终到';
      else if (departed) status='已离站';
      else if (stopEvent===null) status='时刻待定';
      else {
        const prefix=stop===parked ? '停靠中 · ' : upcoming ? (waiting ? '待始发 · ' : '下一站 · ') : '';
        status=prefix+duration(stopEvent-sec)+(departure?' 后开':' 后到');
      }
      if (countdown.textContent!==status) countdown.textContent=status;
    });
    remaining.textContent=finished ? '行程结束' : '剩余 '+calls.filter((s,i)=>i>0 && s.arrive!==null && s.arrive>sec).length+' 站';
  }
  let edges, focusedKey, focusedDay, focusedParkedSig;
  function removeMarker() {
    if (markerSource && map.getSource('selected-train')===markerSource) {
      // Detach cached symbol tiles before the regional renderer resumes.
      if (map.getLayer('selected-train-debug-fallback')) map.removeLayer('selected-train-debug-fallback');
      map.removeLayer('selected-train-caption');
      map.removeLayer('selected-train-heading');
      map.removeSource('selected-train');
    }
    markerSource=null;
    position=null;
    lastCaption=null;
    lastAt=null;
  }
  function clear() {
    run=null;
    lastSecond=null;
    removeMarker();
    focusedKey=null;
    focusedDay=null;
    focusedParkedSig=null;
    regionLive.setFocus(null);
    hero.hidden=details.hidden=true;
    gpsNote.textContent='';
    gpsNote.hidden=true;
    changeCamera('static');
  }
  function destroy() {
    clear();
    if (unsubscribeGps) unsubscribeGps();
  }
  function endpointDwellSample(preDepart,postArrive) {
    if (preDepart) {
      const originAt=trip.matchedPath?.stops?.[0]?.at ?? null;
      if (originAt!==null && model?.path?.pieces?.length) {
        return {at:originAt,speed:0,legStart:originAt,legEnd:trip.matchedPath.stops[1]?.at ?? originAt,dwellKind:'origin'};
      }
      const firstLeg=trip.displayLegs?.find(l=>l.seq===0);
      if (firstLeg) return {at:0,speed:0,dwellTrack:firstLeg,dwellKind:'origin',coord:s=>indexedTrackPoint(firstLeg.path,s).coord};
    }
    if (postArrive) {
      const termIdx=calls.length-1;
      const termAt=trip.matchedPath?.stops?.[termIdx]?.at ?? null;
      if (termAt!==null && model?.path?.pieces?.length) {
        return {at:termAt,speed:0,legStart:trip.matchedPath.stops[termIdx-1]?.at ?? termAt,legEnd:termAt,dwellKind:'terminal'};
      }
      const termLeg=trip.displayLegs?.find(l=>l.seq===termIdx-1);
      if (termLeg) return {at:termLeg.path.at(-1)[0],speed:0,dwellTrack:termLeg,dwellKind:'terminal',coord:s=>indexedTrackPoint(termLeg.path,s).coord};
    }
    return null;
  }
  function draw(updatePanel=true) {
    if (!run) return;
    if (!host.isConnected) { clear(); return; }
    const t=liveTimeline.time();
    const zoom=map?.getZoom?.() ?? 0;
    const active=t>=run.start && t<run.end;
    const preDepart=t>=run.start-originBoardSeconds*1000 && t<run.start;
    const postArrive=t>=run.end && t<run.end+terminalBoardSeconds*1000;
    const sec=(t-run.serviceMidnight)/1000;
    const display=active && trip.displayLegs?.find(l=>l.start<=sec && sec<l.end);
    let sample=active && (display ? displayMotion(display,sec) : model?.state(sec));
    // Runs reconstructed entirely from display legs have no primary dwell pose.
    if (active && !sample) {
      const i=calls.findIndex(c=>c.arrive<=sec && sec<c.depart);
      if (i>=0) {
        const incoming=trip.displayLegs?.find(l=>l.seq===i-1);
        const dwellLeg=incoming || trip.displayLegs?.find(l=>l.seq===i);
        if (dwellLeg) sample={at:incoming ? dwellLeg.path.at(-1)[0] : 0,speed:0,dwellTrack:dwellLeg,
          coord:s=>indexedTrackPoint(dwellLeg.path,s).coord};
      }
    }
    if (!active && zoom>=parkedConsistMinZoom && (preDepart || postArrive)) {
      sample=endpointDwellSample(preDepart,postArrive);
    }
    if (updatePanel) {
      const day=liveTimeline.iso(run.serviceMidnight).slice(0,10);
      const key=sample ? regionLive.runKey(trip.id,day) : null;
      if (focusedKey!==key) {
        if (sample) edges ??= regionLive.routeEdges(trip.geometry,trip.inferredLegs);
        focusedKey=key;
        focusedDay=day;
        focusedParkedSig=null;
        regionLive.setFocus(sample ? {selected:key,id:trip.id,day,edges} : null);
      }
      updateJourney(t,sample);
      follow.hidden=navigation.hidden=!active || !sample || !map || !showTrains;
      jump.hidden=active;
    }
    const source=showTrains && sample && ensureSelectedTrainSource();
    if (!showTrains || !sample || !source) {
      if (position || markerSource) {
        removeMarker();
        changeCamera('static');
      }
      return;
    }
    markerSource=source;
    const {at}=sample;
    let baseCoord=sample.coord || boundedPieceCurve(model.path.pieces,at,sample.legStart ?? -Infinity,sample.legEnd ?? Infinity);
    const prevStop=sample.leg ? calls.findLast(c=>c.depart!==null && c.depart<=sec)
      : (sample.dwellKind==='origin' ? calls[0] : null);
    if (prevStop) baseCoord=platformExit(baseCoord,sample.legStart ?? sample.leg?.sample(0).at ?? at,prevStop.mapPosition || (hasPosition(prevStop) && toMapCoordinates([prevStop.lon,prevStop.lat])),at);
    const trackMeta=sample.display || sample.dwellTrack || model?.path?.flagsAt?.(at) || trip;
    let coord=leftTrackCurve(baseCoord,trackMeta);
    const seconds=Math.floor((t-run.serviceMidnight)/1000);
    const speedKmh=Math.round(sample.speed);
    const activeNumber=activeTrainNumber(trip, calls, seconds);
    const parked=!sample.leg && !sample.display;
    const showParkedConsist=parked && zoom>=parkedConsistMinZoom;
    const serviceDay=focusedDay || liveTimeline.iso(run.serviceMidnight).slice(0,10);
    if (!parked && zoom>=parkedConsistMinZoom && typeof stationYardSlots!=='undefined') {
      if (prevStop && Number.isFinite(prevStop.depart) && Number.isFinite(sample.legStart) && at-sample.legStart<420) {
        coord=stationYardSlots.applyThroatEase(`${trip.id}|${serviceDay}|dep:${Math.round(prevStop.depart)}`,coord,at,sample.legStart);
      }
      const upcomingStop=calls.find((s,i)=>i>0 && s.arrive!==null && s.arrive>sec);
      if (upcomingStop && Number.isFinite(sample.legEnd) && sample.legEnd-at<420) {
        const arrKey=upcomingStop.depart!==null
          ? `${trip.id}|${serviceDay}|dep:${Math.round(upcomingStop.depart)}`
          : `${trip.id}|${serviceDay}|arr:${Math.round(upcomingStop.arrive)}`;
        coord=stationYardSlots.applyThroatEase(arrKey,coord,at,sample.legEnd);
      }
    }
    let caption=lastCaption;
    if (!caption || seconds!==captionSecond || speedKmh!==captionSpeed || activeNumber!==captionNumber || parked!==lastParked) {
      const dwellStop=parked && !sample.dwellKind ? calls.find(c=>c.arrive!==null && c.depart!==null && c.arrive<=seconds && seconds<c.depart) : null;
      const next=calls.find((s,i)=>i>0 && s.arrive!==null && s.arrive>seconds);
      if (sample.dwellKind==='origin' && calls[0]?.depart!==null) {
        caption=activeNumber+'\n\u5f85\u59cb\u53d1 '+calls[0].name+' \u00b7 '+duration(calls[0].depart-seconds)+' \u540e\u5f00';
      } else if (sample.dwellKind==='terminal' && calls.at(-1)?.arrive!==null) {
        caption=activeNumber+'\n\u5df2\u7ec8\u5230 '+calls.at(-1).name+' \u00b7 '+duration(seconds-calls.at(-1).arrive);
      } else if (dwellStop) {
        caption=activeNumber+'\n\u505c\u9760 '+dwellStop.name+' \u00b7 '+duration(dwellStop.depart-seconds)+' \u540e\u5f00';
      } else {
        caption=activeNumber+'\n'+speedKmh+' km/h';
        if (next) caption+='\n-> '+next.name+' ('+duration(next.arrive-seconds)+')';
      }
      if (routeLabel) caption+='\n'+routeLabel;
      captionSecond=seconds;
      captionSpeed=speedKmh;
      captionNumber=activeNumber;
    }
    // Display legs restart their distance at zero. A seek to the same distance
    // on a different leg must still move both the train and its camera.
    const activeTrack=sample.display || sample.leg || sample.dwellTrack || model?.path;
    const moved=at!==lastAt || activeTrack!==lastTrack;
    const nextStop=calls.find((s,i)=>i>0 && s.arrive!==null && s.arrive>sec);
    const departedSec=sample.display ? sample.display.start : (prevStop?.depart ?? calls[0]?.depart);
    const arrivingSec=sample.display ? sample.display.end : (nextStop?.arrive ?? calls.at(-1)?.arrive);
    let opacity=1;
    if (sample.dwellKind==='origin') {
      opacity=stationFadeOpacity(sec,calls[0].depart-originBoardSeconds,Infinity);
    } else if (sample.dwellKind==='terminal') {
      const rem=calls.at(-1).arrive+terminalBoardSeconds-sec;
      opacity=rem<terminalFadeSeconds ? Math.max(0,rem/terminalFadeSeconds) : 1;
    } else if (!parked && zoom<parkedConsistMinZoom) {
      opacity=stationFadeOpacity(sec,departedSec,arrivingSec);
    } else if (zoom>=parkedConsistMinZoom) {
      const pieces=model?.path?.pieces;
      const stopGeo=idx=>{
        const stAt=trip.matchedPath?.stops?.[idx]?.at;
        if (stAt==null || !pieces?.length) return null;
        const p=selectTrackPiece(pieces,stAt,stAt,stAt) || pieces[0];
        return samplePieceGeo(p,stAt).geo;
      };
      if (sample.display) {
        const endG=sample.display.path?.at(-1), nextG=stopGeo(sample.display.seq+1);
        if (endG && nextG && geoDistM([endG[1],endG[2]],nextG)>seamlessPlatformGapM) {
          opacity=Math.min(opacity,stationFadeOpacity(sec,-Infinity,sample.display.end));
        }
        const stG=sample.display.path?.[0], prevG=stopGeo(sample.display.seq);
        if (stG && prevG && geoDistM([stG[1],stG[2]],prevG)>seamlessPlatformGapM) {
          opacity=Math.min(opacity,stationFadeOpacity(sec,sample.display.start,Infinity));
        }
      } else if (parked) {
        const dwellIdx=calls.findIndex(c=>c.arrive!==null && c.depart!==null && c.arrive<=sec && sec<c.depart);
        if (dwellIdx>=0) {
          const curG=stopGeo(dwellIdx);
          const incDisp=trip.displayLegs?.find(l=>l.seq===dwellIdx-1);
          const outDisp=trip.displayLegs?.find(l=>l.seq===dwellIdx);
          const incGap=incDisp?.path?.length && curG ? geoDistM([incDisp.path.at(-1)[1],incDisp.path.at(-1)[2]],curG) : pieceSeamGapM(pieces,at);
          if (incGap>seamlessPlatformGapM) opacity=Math.min(opacity,stationFadeOpacity(sec,calls[dwellIdx].arrive,Infinity));
          if (outDisp?.path?.length && curG && geoDistM([outDisp.path[0][1],outDisp.path[0][2]],curG)>seamlessPlatformGapM) {
            opacity=Math.min(opacity,stationFadeOpacity(sec,-Infinity,calls[dwellIdx].depart));
          }
        }
      } else if (Number.isFinite(sample.legEnd) && pieceSeamGapM(pieces,sample.legEnd)>seamlessPlatformGapM) {
        opacity=Math.min(opacity,stationFadeOpacity(sec,-Infinity,arrivingSec));
      }
    }
    const zoomChanged=lastZoom!==zoom;
    if (!moved && caption===lastCaption && parked===lastParked && !zoomChanged && opacity===1) return;
    lastZoom=zoom;
    lastAt=at;
    lastTrack=activeTrack;
    lastCaption=caption;
    lastParked=parked;
    const firstPose=!position;
    position=coord(at);
    const bearing=trackBearingAt(coord,at,30);
    if (bearing!==null) heading=bearing;
    heading ??= map.getBearing();
    let renderAt=at;
    let renderCoord=coord;
    let parkedVisitKey=null;
    let parkedDwellStart=0;
    if (showParkedConsist && typeof stationYardSlots!=='undefined') {
      if (sample.dwellKind==='origin' && calls[0]?.depart!==null) {
        parkedVisitKey=`${trip.id}|${serviceDay}|dep:${Math.round(calls[0].depart)}`;
        parkedDwellStart=Math.round(calls[0].depart-originBoardSeconds);
      } else if (sample.dwellKind==='terminal' && calls.at(-1)?.arrive!==null) {
        parkedVisitKey=`${trip.id}|${serviceDay}|arr:${Math.round(calls.at(-1).arrive)}`;
        parkedDwellStart=Math.round(calls.at(-1).arrive);
      } else {
        const curDwell=calls.find(c=>c.arrive!==null && c.depart!==null && c.arrive<=seconds && seconds<c.depart);
        if (curDwell) {
          parkedVisitKey=`${trip.id}|${serviceDay}|dep:${Math.round(curDwell.depart)}`;
          parkedDwellStart=Math.round(curDwell.arrive);
        }
      }
      if (parkedVisitKey) {
        const yardPose=stationYardSlots.resolveSelectedParked(parkedVisitKey,position,heading,parkedDwellStart);
        if (yardPose) {
          position=yardPose.headCoord;
          heading=yardPose.bearing;
          renderAt=yardPose.at;
          renderCoord=yardPose.coord;
        }
      }
    }
    const parkedSig=showParkedConsist ? position.map(v=>v.toFixed(6)).join(',')+':'+Math.round(heading) : '';
    if (focusedKey && parkedSig!==focusedParkedSig) {
      focusedParkedSig=parkedSig;
      regionLive.setFocus({selected:focusedKey,id:trip.id,day:focusedDay,edges,
        parkedPose:showParkedConsist ? {coord:position,bearing:heading,visitKey:parkedVisitKey,dwellStartSec:parkedDwellStart} : null});
    }
    const head={type:'Feature',id:1,properties:{caption,bearing:heading,parked,parkedConsist:showParkedConsist,opacity,prefix:activeNumber[0],
      fallback:Boolean(!trackMeta?.osmRouted)},geometry:{type:'Point',coordinates:position}};
    if (sample.leg && sample.leg!==lastLeg) {
      lastLeg=sample.leg;
      departureAt=sample.leg.sample(0).at;
    }
    const features=(parked && !showParkedConsist) ? [head] : trainCarriages(head,renderAt,renderCoord,-Infinity,selectedTrainScale);
    source.setData({type:'FeatureCollection',features});
    // Let wheel, pinch and zoom-button animations finish before re-anchoring.
    if ((moved || firstPose || zoomChanged) && !map.isZooming()) placeCamera();
  }
  function update(selected) {
    if (!selected) { if (run) clear(); return; }
    if (run!==selected) {
      clear();
      run=selected;
      heading=null;
      model ??= makeTrainMotion(trip);
      hero.hidden=details.hidden=false;
      draw();
      if (followView.autoFollow) changeCamera('map');
      else if (trip.liveLine==='catalog' && position && map) {
        map.easeTo({center:position,offset:[0,-mobileFocusShift()],zoom:Math.max(9,map.getZoom()),duration:350});
      }
      return;
    }
    draw();
  }
  return {update,clear,destroy,draw,detachCamera,detachForGps() {
    if (cameraMode==='map' || cameraMode==='navigation') detachCamera();
  },liveSnapshot() {
    if (!run || !position) return null;
    const number=captionNumber || trip.number;
    return {
      id:trip.id,day:run.serviceDate,number,prefix:number?.[0] || '',
      coord:position,bearing:heading,parked:Boolean(lastParked),
      speedKmh:Number.isFinite(captionSpeed) ? captionSpeed : null,label:number
    };
  },selectOnMap() {
    changeCamera(followView.autoFollow ? 'map' : 'static');
  }};
}
