const assert = require('node:assert/strict');
const test = require('node:test');
const {readFileSync} = require('node:fs');
const {resolve} = require('node:path');
const vm = require('node:vm');

let Panel;
vm.runInNewContext(readFileSync(resolve(__dirname, '../custom_components/nimly_access_manager/frontend/panel.js'), 'utf8'), {
  HTMLElement:class { attachShadow() {} },
  customElements:{get() {}, define(_name, component) { Panel = component; }}
});

function setup() {
  const panel = new Panel();
  panel.data = {entry_id:'house', lock_id:'0x1234', lock_name:'Kontor', profiles:[], unlock_history:[], history_limit:200};
  panel.render = () => {};
  panel.refresh = async () => {};
  const preferences = new Map();
  const writes = [];
  let installed;
  panel._hass = {
    states:{}, config:{time_zone:'Europe/Stockholm'}, services:{notify:{mobile_app_phone:{}}},
    fetchWithAuth:async path => {
      assert.equal(path, '/api/config/automation/config/nimly_access_unlock_house');
      return installed ? {ok:true, json:async () => structuredClone(installed)} : {status:404};
    },
    callApi:async (method, path, config) => {
      assert.equal(method, 'POST');
      assert.equal(path, 'config/automation/config/nimly_access_unlock_house');
      writes.push(config);
      installed = structuredClone(config);
    },
    callWS:async msg => {
      assert.equal(msg.type, 'nimly_access_manager/unlock_notifications');
      preferences.set(msg.profile_id, msg.target);
    }
  };
  const save = async (profileId, target) => {
    panel.dialog = {type:'notifications', profile:{id:profileId, name:profileId}, target};
    await panel.saveNotifications();
  };
  return {panel, preferences, writes, save};
}

test('install once, change one recipient, disable independently and repair managed configuration', async () => {
  const {panel, preferences, writes, save} = setup();
  await save('Anna', 'persistent_notification.create');
  await save('Bo', 'persistent_notification.create');
  await save('Anna', 'notify.mobile_app_phone');
  assert.equal(writes.length, 1);
  const [rule] = writes;
  assert.equal(rule.triggers[0].event_type, 'nimly_access_event');
  assert.deepEqual({...rule.triggers[0].event_data}, {entry_id:'house', lock_id:'0x1234', action:'unlock'});
  assert.equal(preferences.get('Anna'), 'notify.mobile_app_phone');
  await save('Anna', '');
  assert.deepEqual([...preferences], [['Anna',''],['Bo','persistent_notification.create']]);
  panel._hass.fetchWithAuth = async () => ({ok:true, json:async () => ({...rule, actions:[]})});
  await save('Bo', 'notify.mobile_app_phone');
  assert.equal(writes.length, 2);
  assert.equal(writes[1].actions[0].action, rule.actions[0].action);
});

test('a failed install or foreign automation preserves existing preferences', async () => {
  const {panel, preferences, writes, save} = setup();
  panel._hass.callApi = async () => { throw new Error('Write denied'); };
  await save('Bo', 'persistent_notification.create');
  assert.match(panel.error, /Write denied/);
  assert.equal(preferences.size, 0);
  panel._hass.fetchWithAuth = async () => ({ok:true, json:async () => ({description:'Personal automation'})});
  await save('Bo', 'persistent_notification.create');
  assert.match(panel.error, /annan automation/);
  assert.equal(writes.length, 0);
  assert.equal(preferences.size, 0);
});

test('history filter preserves historical identities, escapes names and renders local time', () => {
  const {panel} = setup();
  panel.data.unlock_history = [
    {at:'2026-11-01T11:00:00Z', profile_id:null, profile_name:null, method:'zigbee', user_slot:null},
    {at:'2026-07-01T11:00:00Z', profile_id:'a', profile_name:'<Anna>', method:'keypad', user_slot:11}
  ];
  panel.historyPerson = 'a';
  let html = panel.renderHistory();
  assert.match(html, /13:00:00/);
  assert.doesNotMatch(html, /<Anna>|12:00:00/);
  assert.match(html, /<td>&lt;Anna&gt;<\/td>/);
  panel.historyPerson = 'unknown';
  html = panel.renderHistory();
  assert.match(html, /12:00:00/);
  assert.doesNotMatch(html, /13:00:00/);
  assert.match(html, /<td>Okänd användare<\/td>/);
});

test('expiry diagnostics show the recorded PIN owner and explain lock acknowledgement and closure', () => {
  const {panel} = setup();
  panel.data.profiles = [{id:'b', name:'Nuvarande ägare', slot:41}];
  const at = '2026-11-06T15:01:14Z';
  panel.data.expiry_diagnostics = [
    {at, slot:41, event:'acknowledged'},
    {at, slot:41, event:'cleared', profile_name:'<Anna>'}
  ];
  panel.bindEvents = () => {};
  panel.shadowRoot = {innerHTML:'', querySelector:() => null, querySelectorAll:() => []};
  Panel.prototype.render.call(panel);
  const table = panel.shadowRoot.innerHTML.split('Automatisk återkallelse av PIN')[1].split('</table>')[0];
  assert.match(table, /<th>Användare<\/th>/);
  assert.match(table, /<td>&lt;Anna&gt;<\/td>\s*<td>Ärendet avslutat<\/td>/);
  assert.match(table, /16:01:14<\/td>\s*<td>Namn saknas<\/td>\s*<td>Låset kvitterade PIN-raderingen<\/td>/);
  assert.doesNotMatch(table, /Nuvarande ägare|<Anna>/);
});

test('history stays collapsed or expanded when the panel refreshes', () => {
  const {panel} = setup();
  const root = {innerHTML:'', querySelector:() => null, querySelectorAll:() => []};
  panel.shadowRoot = root;
  panel.bindEvents = () => {};
  const render = Panel.prototype.render.bind(panel);
  render();
  assert.match(root.innerHTML, /data-history\s*><summary>Händelselogg/);
  root.querySelector = selector => selector === '[data-history]' ? {open:true} : null;
  render();
  assert.match(root.innerHTML, /data-history open><summary>Händelselogg/);
  root.querySelector = selector => selector === '[data-history]' ? {open:false} : null;
  render();
  assert.match(root.innerHTML, /data-history\s*><summary>Händelselogg/);
});

test('profile sections keep independent open states across refreshes, profiles and locks', async () => {
  const {panel} = setup();
  const profiles = [{id:'a', name:'Anna', slot:3}, {id:'b', name:'Bo', slot:4}];
  const status = {...panel.data, profiles};
  const garage = {...status, entry_id:'garage', lock_name:'Garage'};
  panel._hass.callWS = async () => ({...status, doors:[status, garage]});
  panel.render = Panel.prototype.render;
  panel.refresh = Panel.prototype.refresh;
  panel.bindEvents = () => {};
  const sections = new Map();
  panel.shadowRoot = {
    querySelector:() => null,
    querySelectorAll:() => [...sections.values()].filter(el => el.dataset.profileSection),
    set innerHTML(html) {
      sections.clear();
      for (const [, attrs, title] of html.matchAll(/<details\b([^>]*)><summary>([^<]+)<\/summary>/g)) {
        const key = attrs.match(/data-profile-section="([^"]+)"/)?.[1];
        sections.set(key?.split('/')[0] + ':' + title, {open:/\sopen\b/.test(attrs), dataset:{profileSection:key}});
      }
    }
  };
  const titles = ['Befintlig bricka', 'Tekniska detaljer', 'Avancerat – äldre PIN'];
  const openStates = (door = 'house') => titles.map(title => sections.get(door + ':' + title).open);
  await panel.refresh();
  panel.toggleProfile('a');
  assert.deepEqual(openStates(), [false, false, false]);
  for (const title of titles) sections.get('house:' + title).open = true;
  await panel.refresh();
  assert.deepEqual(openStates(), [true, true, true]);
  sections.get('house:Befintlig bricka').open = false;
  await panel.refresh();
  assert.deepEqual(openStates(), [false, true, true]);
  panel.toggleProfile('b');
  assert.deepEqual(openStates(), [false, false, false]);
  panel.toggleProfile('a');
  assert.deepEqual(openStates(), [false, true, true]);
  assert.deepEqual(openStates('garage'), [false, false, false]);
});

test('adding a discovered lock refreshes the shared overview and ignores older pending status', async () => {
  const {panel} = setup();
  const old = panel.data;
  panel.selectedEntryId = old.entry_id;
  panel.refresh = Panel.prototype.refresh;
  let finishOld;
  const calls = [];
  panel._hass.callWS = async msg => {
    calls.push({...msg});
    if (msg.type.endsWith('/device_add')) return {entry_id:'second'};
    if (calls.length === 1) return new Promise(resolve => { finishOld = resolve; });
    return {...old, doors:[old, {...old, entry_id:'second', lock_name:'Garage'}]};
  };
  const earlier = panel.refresh();
  await panel.addDevice('0x00000000000000bb', 'house');
  finishOld({...old, doors:[old]});
  await earlier;
  assert.deepEqual(panel.doors.map(d => d.entry_id), ['house', 'second']);
  assert.equal(panel.data.entry_id, 'house');
  assert.deepEqual(calls, [
    {type:'nimly_access_manager/status', overview:true},
    {type:'nimly_access_manager/device_add', entry_id:'house', ieee_address:'0x00000000000000bb'},
    {type:'nimly_access_manager/status', overview:true}
  ]);
});

test('one user tile shows both doors and the editor submits one identity with both assignments', () => {
  const {panel} = setup();
  const anna = {id:'a', name:'Anna', category:'family', slot:3, managed:true};
  const front = {...panel.data, model:'NimlyCodePRO', supported:true, supports_pin:true, profiles:[anna]};
  const back = {...front, entry_id:'back', lock_name:'Groventré', model:'NimlyCode', profiles:[{...anna,slot:5}]};
  panel.data = front;
  panel.overview = {doors:[front, back]};
  panel.expandedProfileId = 'a';
  panel.bindEvents = () => {};
  panel.shadowRoot = {innerHTML:'', querySelector:() => null, querySelectorAll:() => []};
  Panel.prototype.render.call(panel);
  const html = panel.shadowRoot.innerHTML;
  assert.equal((html.match(/class="person-name">Anna/g) || []).length, 1);
  assert.match(html, /2 lås · PIN/);
  assert.doesNotMatch(html, /data-lock-select/);
  assert.equal((html.match(/data-new-method="fingerprintsensor"/g) || []).length, 1);
  panel.openEditor('a');
  assert.equal((panel.renderDialog().match(/checked disabled/g) || []).length, 2);
  back.profiles = [];
  panel.openEditor('a', 'back');
  assert.match(panel.renderDialog(), /value="back" checked>/);
  const fields = {'#profile-name':'Anna', '#profile-category':'family'};
  panel.shadowRoot.querySelector = key => ({value:fields[key] || ''});
  panel.shadowRoot.querySelectorAll = () => [{value:'house'}, {value:'back'}];
  let command;
  panel.run = msg => { command = msg; };
  panel.saveProfile();
  assert.equal(command.profile_id, 'a');
  assert.equal(command.entry_ids.join(','), 'house,back');
});
