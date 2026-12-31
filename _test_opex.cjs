// Regression test for the OPEX module (reads shipping_schedule.html + shipping_data/*)
// Run: node _test_opex.cjs
const fs = require('fs');
const vm = require('vm');
const path = require('path');
const ROOT = __dirname;

let pass = 0, fail = 0;
function ok(cond, msg) {
  if (cond) { pass++; console.log('  PASS', msg); }
  else { fail++; console.log('  FAIL', msg); }
}

function parseCSV(text) {
  text = text.replace(/^\ufeff/, '');
  const rows = [];
  let row = [], cur = '', inQ = false;
  for (let i = 0; i < text.length; i++) {
    const c = text[i];
    if (inQ) {
      if (c === '"') {
        if (text[i+1] === '"') { cur += '"'; i++; }
        else inQ = false;
      } else cur += c;
    } else if (c === '"') inQ = true;
    else if (c === ',') { row.push(cur); cur = ''; }
    else if (c === '\n') {
      if (text[i-1] === '\r') cur = cur.slice(0, -1);
      row.push(cur); rows.push(row); row = []; cur = '';
    } else cur += c;
  }
  if (cur.length || row.length) { row.push(cur); rows.push(row); }
  const hdr = rows.shift();
  return rows.filter(r => r.length && r.some(x => x !== '')).map(r => {
    const o = {}; hdr.forEach((h, i) => o[h] = r[i] || ''); return o;
  });
}

const html = fs.readFileSync(path.join(ROOT, 'shipping_schedule.html'), 'utf8');
const scripts = [...html.matchAll(/<script\b[^>]*>([\s\S]*?)<\/script>/gi)].map(m => m[1]);
const opexScript = scripts[scripts.length - 1];
const engStart = html.indexOf('// ============ REAL SEA-ROUTE DISTANCE ENGINE');
const engEnd = html.indexOf('// Look up sailing distance for a row in DIST_RAW via haversine');
const engine = html.slice(engStart, engEnd);
const simStart = html.indexOf('function buildSimilarShipList');
const simEnd = html.indexOf('function getVesselGrt(code)');
const simBlock = html.slice(simStart, simEnd);
const havStart = html.indexOf('function haversineNM');
const havBlock = html.slice(havStart, html.indexOf('// Simple canal routing check', havStart));

const ports = parseCSV(fs.readFileSync(path.join(ROOT, 'shipping_data/ports.csv'), 'utf8'));
const vessels = parseCSV(fs.readFileSync(path.join(ROOT, 'shipping_data/vessels.csv'), 'utf8'));
const dists = parseCSV(fs.readFileSync(path.join(ROOT, 'shipping_data/distances.csv'), 'utf8'));
const best = parseCSV(fs.readFileSync(path.join(ROOT, 'shipping_data/cul_vessel_bestmodel.csv'), 'utf8'));
const particular = parseCSV(fs.readFileSync(path.join(ROOT, 'shipping_data/cul_ship_particular.csv'), 'utf8'));
const ptx = JSON.parse(fs.readFileSync(path.join(ROOT, 'shipping_data/ptx_averages.json'), 'utf8'));
const proforma = JSON.parse(fs.readFileSync(path.join(ROOT, 'shipping_data/allegro_proforma_lanes.json'), 'utf8'));
const speedProf = JSON.parse(fs.readFileSync(path.join(ROOT, 'shipping_data/actual_speed_profile.json'), 'utf8'));
const stayProf = JSON.parse(fs.readFileSync(path.join(ROOT, 'shipping_data/port_stay_profile.json'), 'utf8'));

const prelude = `
const _els = {
  opexLsfoP:{value:'580'}, opexMgoP:{value:'720'}, opexHsfoP:{value:'480'},
  opexSpeed:{value:''}, opexSpeedMeta:{innerHTML:''}
};
const document = { getElementById:(id)=>_els[id]||null };
const CSV_GITHUB = 'https://LeahLiuL.github.io/Schedule-Simulation/shipping_data';
const PORTS_DATA = __PORTS__;
const VESSELS_DATA = __VESSELS__;
const DIST_RAW = __DISTS__;
const BESTMODEL_DATA = __BEST__;
const PARTICULAR_DATA = __PART__;
const PTX_AVG = __PTX__;
let PORTS = {};
function buildPortMap(){ PORTS = {}; PORTS_DATA.forEach(r=>PORTS[r[0]]=r); }
function buildPortCoords(){ PORT_COORDS = {}; PORTS_DATA.forEach(r=>{ if(r[6]&&r[7]) PORT_COORDS[r[0]]=[parseFloat(r[6]),parseFloat(r[7])]; }); }
function distKey(a,b){ return a<b?a+'|'+b:b+'|'+a; }
function getPortManIn(c){ const r=PORTS[c]; return r ? (parseFloat(r[3])||0) : 0; }
function getVesselName(c){ const r=VESSELS_DATA.find(v=>v.code===c); return r?r.name:''; }
function fmtUSD(v){ if(!isFinite(v)) return '--'; return '$'+Math.round(v).toLocaleString('en-US'); }
function getUniqueVessels(){ const m={}, out=[]; VESSELS_DATA.forEach(v=>{ if(!m[v.code]){ m[v.code]=1; out.push({code:v.code,name:v.name}); } }); return out; }
function lookupFuelRates(code, speed){
  const tiers=VESSELS_DATA.filter(v=>v.code===code);
  if(!tiers.length) return {lsfo:0,hsfo:0,mgo:0};
  const exact=tiers.find(t=>Math.abs(t.speed-speed)<0.01);
  if(exact) return {lsfo:exact.lsfo,hsfo:exact.hsfo,mgo:exact.mgo};
  tiers.sort((a,b)=>a.speed-b.speed);
  if(speed<=tiers[0].speed) return {lsfo:tiers[0].lsfo,hsfo:tiers[0].hsfo,mgo:tiers[0].mgo};
  if(speed>=tiers.at(-1).speed) return {lsfo:tiers.at(-1).lsfo,hsfo:tiers.at(-1).hsfo,mgo:tiers.at(-1).mgo};
  for(let i=0;i<tiers.length-1;i++){
    if(speed>=tiers[i].speed&&speed<=tiers[i+1].speed){
      const r=(speed-tiers[i].speed)/(tiers[i+1].speed-tiers[i].speed);
      return {lsfo:tiers[i].lsfo+r*(tiers[i+1].lsfo-tiers[i].lsfo),
              hsfo:tiers[i].hsfo+r*(tiers[i+1].hsfo-tiers[i].hsfo),
              mgo:tiers[i].mgo+r*(tiers[i+1].mgo-tiers[i].mgo)};
    }
  }
  return {lsfo:0,hsfo:0,mgo:0};
}
`;

const testCode = `
buildPortMap(); buildPortCoords();
OPEX_PROFORMA = __PROFORMA__;
SPEED_PROFILE = __SPEED__;
PORT_STAY_PROFILE = __STAY__;
console.log('--- OPEX regression ---');
ok(OPEX_PROFORMA && OPEX_PROFORMA.lanes.length > 100, 'Allegro proforma lanes loaded (' + OPEX_PROFORMA.lanes.length + ')');
ok(SPEED_PROFILE && SPEED_PROFILE.stats.afterMad < SPEED_PROFILE.stats.raw,
   'Cleaned speed asset retained for reference (' + SPEED_PROFILE.stats.raw + ' -> ' + SPEED_PROFILE.stats.afterMad + ')');
ok(Object.values(PTX_AVG).some(p=>Object.values(p).some(e=>e.nExcluded>0)), 'PTX excluded detail present');

const st3 = OPEX_PROFORMA.lanes.find(l=>l.code==='ST3');
ok(st3 && st3.ports.length === 7, 'ST3 proforma = 7 port calls');
ok(st3.ports.every(p=>p.port && p.terminal), 'ST3 every port has terminal code');

// Speed range = TCD / Data Manager tiers (no Daily Movement dependency)
const cu = opexSpeedInfo('CUHP');
ok(cu.source === 'TCD / Data Manager', 'Speed source = TCD / Data Manager');
ok(cu.n >= 3 && cu.min === cu.tcdMin && cu.max === cu.tcdMax && cu.default === cu.tcdMax,
   'CUHP speed = TCD tiers, default = max (' + cu.min + '–' + cu.max + ' kn)');
const h7 = opexSpeedInfo('H728');
ok(h7.default === h7.tcdMax, 'H728 default = TCD max tier');
// Simulate a Data Manager edit to vessels.csv speed tiers
VESSELS_DATA.push({code:'CUHP',name:'CUL HAIPHONG',speed:21.5,lsfo:0,hsfo:0,mgo:0,ps_lsfo:0,ps_mgo:0,hire:0});
ok(opexSpeedInfo('CUHP').max === 21.5, 'Data Manager speed edit immediately reflected in OPEX');
VESSELS_DATA.pop();

// Build scenario ST3 / CUHP
OPEX_STATE.rotation = opexLanePorts('ST3');
OPEX_STATE.vessel = 'CUHP';
OPEX_STATE.speed = opexSpeedInfo('CUHP').default;
const sc = opexComputeScenario({id:'BASE',label:'BASE',vesselCode:'CUHP',speed:OPEX_STATE.speed,lane:'ST3',ports:OPEX_STATE.rotation,isBaseline:true});
ok(!!sc, 'Scenario computed');
ok(sc.rows.length === 6, '6 sailing legs for closed ST3 rotation (got ' + sc.rows.length + ')');
ok(sc.totalDist > 1000 && sc.totalDist < 5000, 'Total sea distance plausible (' + Math.round(sc.totalDist) + ' nm)');
ok(sc.fuel > 0 && sc.hire > 0 && sc.ptx >= 0, 'Fuel / Hire / PTX computed (' + [sc.fuel,sc.hire,sc.ptx].map(x=>Math.round(x)).join(' / ') + ')');
ok(Math.abs(sc.total - (sc.fuel+sc.hire+sc.ptx)) < 0.01, 'Total OPEX = Fuel + Hire + PTX');
ok(sc.rows.every(r => isFinite(r.fuelCost) && isFinite(r.hireCost) && isFinite(r.ptxCost) && isFinite(r.portTotal)), 'No NaN in per-port costs');
ok(sc.rows.every(r => r.timeSource && r.ptxSource && r.distSource), 'Every row carries source labels');
ok(sc.ptxCoverage > 0, 'PTX coverage > 0 (' + sc.ptxCoverage + '%)');

// Wait / Stay override takes effect across scenarios
const before = sc.total;
const key = sc.rows[0].code + '|' + sc.rows[0].terminal;
opexEditPortTime(key, 'waitHrs', sc.rows[0].waitHrs + 24);
const sc2 = opexComputeScenario(sc);
ok(sc2.total > before, 'Editing wait time increases OPEX');
ok(sc2.rows[0].timeSource !== sc.rows[0].timeSource, 'Override marked as Manual');
delete OPEX_STATE.portOverrides[key];

// Per-scenario speed editing in the comparison table
ok(typeof opexEditScenarioSpeed === 'function' && typeof opexResetScenarioSpeed === 'function',
   'Per-scenario speed editing / reset available');
ok(Object.prototype.hasOwnProperty.call(OPEX_STATE, 'speedOverrides'), 'Speed overrides persisted in OPEX_STATE');
const scSlow = opexComputeScenario({...sc, speed: Math.max(opexSpeedInfo('CUHP').min, sc.speed - 3)});
ok(scSlow && isFinite(scSlow.total) && scSlow.total !== sc.total, 'Changing speed recomputes scenario costs');

// Best Model / capacity fields present
const bm = opexBestModelFields('CUHP');
ok(bm.maxTeu !== '' || bm.bsa !== '', 'Best Model TEU/BSA available for CUHP');

// PTX cleaning invariants
let maxRatio = 0, combosWithExcl = 0;
for(const ship of Object.keys(PTX_AVG)) for(const e of Object.values(PTX_AVG[ship])){
  if(e.nExcluded > 0) combosWithExcl++;
  if(e.n > 0) maxRatio = Math.max(maxRatio, e.nExcluded/e.n);
}
const lowConf = Object.values(PTX_AVG).flatMap(p=>Object.values(p)).filter(e=>e.low_confidence).length;
ok(combosWithExcl > 50 && lowConf <= 10, 'PTX outlier cleaning bounded (' + combosWithExcl + ' combos, low_conf ' + lowConf + ', max drop ' + (maxRatio*100).toFixed(0) + '%)');
`;

const code = prelude
  .replace('__PORTS__', JSON.stringify(ports.map(r => [r.code,r.name_en,r.name_cn||'',r.man_in||'',r.portstay_time||'',r.wait_time||'',r.lat||'',r.lon||''])))
  .replace('__VESSELS__', JSON.stringify(vessels.map(r => ({code:r.vessel_code,name:r.vessel_name,speed:parseFloat(r.speed_knots)||0,
    lsfo:parseFloat(r.lsfo_mt_day)||0,hsfo:parseFloat(r.hsfo_mt_day)||0,mgo:parseFloat(r.mgo_mt_day)||0,
    ps_lsfo:parseFloat(r.portstay_lsfo_mt_day)||0,ps_mgo:parseFloat(r.portstay_mgo_mt_day)||0,hire:parseFloat(r.hire_daily)||0}))))
  .replace('__DISTS__', JSON.stringify(dists.map(r => [r.from_port,r.to_port,Math.round(parseFloat(r.distance_nm)||0),r.source||''])))
  .replace('__BEST__', JSON.stringify(best))
  .replace('__PART__', JSON.stringify(particular))
  .replace('__PTX__', JSON.stringify(ptx))
  + '\n' + havBlock + '\n' + engine + '\n' + simBlock + '\n' + opexScript + '\n' + testCode
  .replace('__PROFORMA__', JSON.stringify(proforma))
  .replace('__SPEED__', JSON.stringify(speedProf))
  .replace('__STAY__', JSON.stringify(stayProf));

const ctx = { console, ok };
try { vm.runInNewContext(code, ctx); }
catch (e) { console.log('RUNTIME ERROR:', e.stack); fail++; }
console.log('---', pass + ' passed,', fail, 'failed ---');
process.exit(fail ? 1 : 0);
