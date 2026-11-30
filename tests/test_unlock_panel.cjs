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
  panel.data = {entry_id:'house', profiles:[], unlock_history:[], history_limit:200};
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
  assert.deepEqual({...rule.triggers[0].event_data}, {entry_id:'house', lock_id:'huvudentre', action:'unlock'});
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
