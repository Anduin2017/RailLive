"""Sample rendered G3649 glyph pixels across the 11:55 window boundary in both directions."""
import asyncio
import sys
from browser_driver import drive

async def check(ev,wait):
    await ev("""window.seek=s=>liveTimeline.jump(liveTimeline.midnight('2026-11-19')+1000*s);
      window.feats=()=>map.getSource('region-trains')?._data.features || [];
      window.head=()=>feats().find(f=>f.properties.number==='G3649');
      seek(42885);void map.jumpTo({center:toMapCoordinates([114.48,38]),zoom:10});""")
    await wait("head()")
    await ev("void map.jumpTo({center:head().geometry.coordinates,zoom:10});")
    await wait("map.isStyleLoaded()")
    for sign,start in [(1,42885),(-1,42930)]:
        await ev(f"""seek({start});var speedInputForTest=document.querySelector('#live-speed');speedInputForTest.value='32';speedInputForTest.dispatchEvent(new Event('change'));document.querySelector('[data-rate="{sign}"]').click()""")
        # queryRenderedFeatures also returns fading symbols. Count the dark
        # antialiased strokes of the actual first line in the WebGL framebuffer.
        result=await ev("""new Promise(resolve=>{
          let samples=0, absent=0, weak=0;
          const begin=performance.now(), canvas=map.getCanvas(), gl=canvas.getContext('webgl')||canvas.getContext('experimental-webgl');
          function frame(){
            const f=map.queryRenderedFeatures({layers:['region-label']}).find(f=>f.properties.number==='G3649');
            samples++;
            if(!f)absent++;
            else {
              // Labels use text-variable-anchor so they may dodge to top/left/right near stations or trains.
              // Probe a compact box around the train anchor for dark label ink to catch any fade-out flicker.
              const p=map.project(f.geometry.coordinates), k=canvas.width/canvas.clientWidth;
              const halfW=76, halfH=46;
              const w=Math.ceil(halfW*2*k), h=Math.ceil(halfH*2*k), pixels=new Uint8Array(w*h*4);
              const rx=Math.max(0,Math.round((p.x-halfW)*k));
              const ry=Math.max(0,canvas.height-Math.round((p.y+halfH)*k));
              const cw=Math.min(w,canvas.width-rx), ch=Math.min(h,canvas.height-ry);
              gl.readPixels(rx,ry,cw,ch,gl.RGBA,gl.UNSIGNED_BYTE,pixels);
              let ink=0;
              for(let i=0;i<cw*ch*4;i+=4)
                if(pixels[i]<130 && pixels[i+1]-pixels[i]>14 && pixels[i+1]-pixels[i]<32 && pixels[i+2]>pixels[i+1] && pixels[i+2]-pixels[i+1]<8)ink++;
              if(ink<12)weak++;
            }
            if(performance.now()-begin>2200){map.off('render',frame);resolve({samples,absent,weak})}
          }
          map.on('render',frame);map.triggerRepaint();
        })""")
        print(sign,result,flush=True)
        await ev("document.querySelector('[data-rate=\"0\"]').click()")
        assert result['samples']>10 and not result['absent'] and not result['weak'], result
asyncio.run(drive(sys.argv[1],check))
