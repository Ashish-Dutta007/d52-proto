document.addEventListener('DOMContentLoaded', () => {
// Map init
const map = L.map('map').setView([56.9, -3.8], 8);
const baseOSM = L.tileLayer('https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png', { maxZoom: 19 }).addTo(map);

const lcBox = document.getElementById('lc-boxes');
const lcthresh = document.getElementById('lcthresh');

// fetch classes once
fetch('/api/landcover').then(r=>r.json()).then(items=>{
  // items: [{lc_code, lc_name}, ...]
  lcBox.innerHTML = items.map(it =>
    `<label><input type="checkbox" class="lc" value="${it.lc_code}"> ${it.lc_name || ('Class '+it.lc_code)}</label>`
  ).join('<br>');
  lcBox.addEventListener('change', () => loadLayer());
  lcthresh.addEventListener('change', () => loadLayer());
});

// helper to get selected codes
function selectedLC() {
  const box = document.getElementById('lc-boxes');
  if (!box) return '';
  return Array.from(box.querySelectorAll('input.lc:checked'))
              .map(x => x.value).join(',');
}



map.createPane('dataPane');
map.getPane('dataPane').style.zIndex = 450;
// Overlays
let dataLayer = null;                   // your CWBPT polygons per (period, month)
const aoiLayer = new L.FeatureGroup();  // user AOIs live here (toggleable)
aoiLayer.addTo(map);

// Layers control (base + overlays)
const layersControl = L.control.layers({ "OpenStreetMap": baseOSM }, { "AOI": aoiLayer }, { collapsed: false }).addTo(map);

// Geocoder & Locate
new L.Control.Geocoder().addTo(map);
L.control.locate({ position: "topright" }).addTo(map);

// Draw control (enable only in Researcher mode)
const drawCtrl = new L.Control.Draw({
  position: 'topright',
  draw: { polygon: true, rectangle: true, circle: true },
  edit: { featureGroup: aoiLayer }
});

// Mode toggle
let mode = 'viewer';
document.getElementById('mode-viewer').onclick = () => {
  mode = 'viewer';
  try { map.removeControl(drawCtrl); } catch (e) {}
};
document.getElementById('mode-researcher').onclick = () => {
  mode = 'researcher';
  try { map.addControl(drawCtrl); } catch (e) {}
};

// Month dropdown
const monthSel = document.getElementById('month');
for (let m = 1; m <= 12; m++) {
  const opt = document.createElement('option');
  opt.value = m; opt.textContent = m;
  monthSel.appendChild(opt);
}
monthSel.value = 7;

function getLcthresh() {
  const el = document.getElementById('lcthresh');
  return el ? Number(el.value) : 0;  // default 0 if control not present yet
}
let refreshTimer;
function getBbox() {
  const b = map.getBounds();
  return [b.getWest(), b.getSouth(), b.getEast(), b.getNorth()].join(',');
}
// Load data layer and register in Layers control
async function loadLayer() {
  const period = document.getElementById('period').value;
  const month  = document.getElementById('month').value;
  const lc = selectedLC();
  const b = map.getBounds();
  const bbox = [b.getWest(), b.getSouth(), b.getEast(), b.getNorth()].join(',');
  const lct = getLcthresh();
  const url = `/api/features?metric=CWBPT&period=${encodeURIComponent(period)}&month=${month}&bbox=${bbox}` +
            (lc ? `&lc=${lc}&lcthresh=${lct}` : '');

  const gj = await fetch(url).then(r => r.json()).catch(() => null);
  const feats = (gj && Array.isArray(gj.features)) ? gj.features.length : 0;
  if (!feats) {
    if (dataLayer) dataLayer.clearLayers();
    return;
  }

  if (!dataLayer) {
    dataLayer = L.geoJSON(gj, {
      pane: 'dataPane',
      style: f => {
        const v = Number(f.properties?.Change ?? 0);
        const a = Math.min(Math.abs(v)/150, 0.8);
        return { color:'#333', weight:1, fillColor: v>=0 ? `rgba(0,0,255,${a})` : `rgba(255,0,0,${a})`, fillOpacity:0.8 };
      },
      onEachFeature: (f, lyr) => {
        const m = f.properties?.Month ?? Number(document.getElementById('month').value);
        lyr.bindPopup(`id: ${f.properties?.id_1km}<br/>Month: ${m}<br/>Change: ${Number(f.properties?.Change ?? 0).toFixed(2)} mm`);
      }
    }).addTo(map);
    layersControl.addOverlay(dataLayer, `CWBPT (${period}) • M${month}`);
  } else {
    layersControl.removeLayer(dataLayer);
    dataLayer.clearLayers();
    dataLayer.addData(gj);
    layersControl.addOverlay(dataLayer, `CWBPT (${period}) • M${month}`);
  }
}





// refresh on map stop-moving (debounced)
map.on('moveend', () => {
  clearTimeout(refreshTimer);
  refreshTimer = setTimeout(loadLayer, 250);
})

  //try { map.fitBounds(dataLayer.getBounds(), { padding: [20, 20] }); } catch (e) {}



document.getElementById('load').onclick = loadLayer;
loadLayer();

// Drawing → submit job; AOI gets its own popup + toggleable layer
map.on(L.Draw.Event.CREATED, async (e) => {
  // normalize circles to polygons for GeoJSON jobs
  let layer = e.layer;
  if (layer instanceof L.Circle) {
    layer = L.circle(layer.getLatLng(), { radius: layer.getRadius() }); // still circle on map
  }
  aoiLayer.addLayer(layer);

  // default popup before job runs
  layer.bindPopup("AOI drawn — submitting job…").openPopup();

  if (mode !== 'researcher') return;

  const aoi    = layer.toGeoJSON();  // Leaflet handles circle GeoJSON (as Point with radius) – OK for prototype
  const period = document.getElementById('period').value;
  const month  = parseInt(document.getElementById('month').value, 10);
  const lc = selectedLC(); 
  const payload = { aoi_geojson: aoi, metric: "CWBPT", period, month, operation: "zonal_stats",lc_codes: lc ? lc.split(',').map(Number) : [] };

  try {
    const res = await fetch('/api/jobs', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    });
    const out = await res.json();

    const jobsPane = document.getElementById('jobs');
    const box = document.createElement('div');
    box.className = 'job';

    if (out.status === 'done') {
      const html = `
        <b>${out.job_id}</b><br/>
        Mean : ${out.stats.weighted_mean_change_mm.toFixed(2)} mm<br/>
        Min: ${out.stats.min_change_mm.toFixed(2)} • Max: ${out.stats.max_change_mm.toFixed(2)}<br/>
        <a href="${out.files.csv}" target="_blank">CSV</a> •
        <a href="${out.files.geojson}" target="_blank">Clipped GeoJSON</a> •
        <a href="${out.files.provenance}" target="_blank">Provenance</a>`;
      layer.bindPopup(html).openPopup();
      box.innerHTML = html;
    } else {
      layer.bindPopup(`Job error: ${out.error || 'unknown'}`).openPopup();
      box.textContent = JSON.stringify(out);
    }
    jobsPane.prepend(box);
  } catch (err) {
    layer.bindPopup(`Job submit failed: ${err}`).openPopup();
  }
});

});
