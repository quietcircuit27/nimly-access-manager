const assert = require('node:assert/strict');
const test = require('node:test');
const {readFileSync} = require('node:fs');
const {resolve} = require('node:path');
const vm = require('node:vm');

let Panel;
const panelWindow = {};
vm.runInNewContext(readFileSync(resolve(__dirname, '../custom_components/nimly_access_manager/frontend/panel.js'), 'utf8'), {
  HTMLElement:class { attachShadow() {} },
  crypto:require('node:crypto').webcrypto,
  window:panelWindow, CustomEvent:class { constructor(type, options) { this.type = type; this.detail = options.detail; } },
  customElements:{get() {}, define(_name, component) { Panel = component; }}
});

function setup() {
  const panel = new Panel();
  panel.data = {entry_id:'house', lock_id:'0x1234', lock_name:'Kontor', profiles:[], unlock_history:[], history_limit:200};
  panel.render = () => {};
  panel.refresh = async () => {};
  const preferences = new Map();
  const writes = [];
  const installed = new Map();
  const pathPrefix = 'config/automation/config/';
  panel._hass = {
    states:{}, config:{time_zone:'Europe/Stockholm'}, services:{notify:{mobile_app_phone:{}}},
    fetchWithAuth:async path => {
      assert.ok(path.startsWith('/api/' + pathPrefix));
      const rule = installed.get(path.slice(5 + pathPrefix.length));
      return rule ? {ok:true, json:async () => structuredClone(rule)} : {status:404};
    },
    callApi:async (method, path, config) => {
      assert.equal(method, 'POST');
      assert.ok(path.startsWith(pathPrefix));
      writes.push(config);
      installed.set(path.slice(pathPrefix.length), structuredClone(config));
    },
    callWS:async msg => {
      assert.equal(msg.type, 'nimly_access_manager/unlock_notifications');
      assert.equal('entry_id' in msg, false);
      preferences.set(msg.profile_id, msg.target);
    }
  };
  const save = async (profileId, target) => {
    panel.dialog = {type:'notifications', profile:{id:profileId, name:profileId}, target};
    await panel.saveNotifications();
  };
  return {panel, preferences, writes, save, installed};
}

test('install once, change one recipient, disable independently and repair managed configuration', async () => {
  const {panel, preferences, writes, save} = setup();
  await save('Anna', 'persistent_notification.create');
  await save('Bo', 'persistent_notification.create');
  await save('Anna', 'notify.mobile_app_phone');
  assert.equal(writes.length, 1);
  const [rule] = writes;
  assert.equal(rule.triggers[0].event_type, 'nimly_access_event');
  assert.deepEqual({...rule.triggers[0].event_data}, {action:'unlock'});
  const [send] = rule.actions;
  assert.equal(send.then[0].action, 'notify.send_message');
  assert.equal(send.then[0].target.entity_id, 'notify.familjens_telefoner');
  assert.equal(send.else[0].action, '{{ trigger.event.data.notify_target }}');
  assert.match(send.then[0].data.message, /trigger\.event\.data\.lock_name/);
  assert.equal(preferences.get('Anna'), 'notify.mobile_app_phone');
  panel.data = {...panel.data, entry_id:'back', lock_name:'Groventré'};
  panel._hass.services.notify.familjens_telefoner = {};
  await save('Anna', 'notify.familjens_telefoner');
  assert.equal(writes.length, 1);
  assert.equal(preferences.get('Anna'), 'notify.familjens_telefoner');
  panel.data.entry_id = 'house';
  await save('Anna', '');
  assert.deepEqual([...preferences], [['Anna',''],['Bo','persistent_notification.create']]);
  panel._hass.fetchWithAuth = async () => ({ok:true, json:async () => ({...rule, actions:[]})});
  await save('Bo', 'notify.mobile_app_phone');
  assert.equal(writes.length, 2);
  assert.deepEqual(writes[1].actions, rule.actions);
});

test('saving the person upgrades the existing rule in place and shows inactive rules for their doors', async () => {
  const {panel, writes, save, installed} = setup();
  const id = 'nimly_access_unlock_house';
  const entity = {entity_id:'automation.nimly', state:'on', attributes:{id}};
  panel._hass.states[entity.entity_id] = entity;
  installed.set(id, {alias:'Entrénotiser', trace:{stored_traces:8}, description:'Personer och notismottagare väljs i Nimly Access Manager (house).',
    triggers:[{event_data:{entry_id:'house', lock_id:'huvudentre', action:'unlock'}}]});
  panel.data.entry_id = 'back';
  await save('Anna', 'notify.mobile_app_phone');
  assert.equal(writes.length, 1);
  assert.deepEqual([...installed.keys()], [id]);
  assert.equal(installed.get(id).alias, 'Entrénotiser');
  assert.deepEqual(installed.get(id).trace, {stored_traces:8});
  assert.deepEqual({...installed.get(id).triggers[0].event_data}, {action:'unlock'});
  await save('Bo', 'notify.mobile_app_phone');
  assert.equal(writes.length, 1);
  const backId = 'nimly_access_unlock_back';
  panel._hass.states['automation.back'] = {entity_id:'automation.back', state:'off', attributes:{id:backId}};
  const person = {id:'a', name:'Anna'};
  panel.overview = {people:[person], doors:['house', 'back'].map(entry_id => ({entry_id, profiles:[person]}))};
  panel.dialog = {type:'notifications', profile:person, target:''};
  assert.ok(panel.renderDialog().includes('/config/automation/edit/' + backId));
  panel.overview.doors[1].profiles = [];
  assert.ok(!panel.renderDialog().includes('/config/automation/edit/' + backId));
});

function originalRule(entryId, lockId) {
  return {
    alias:'Entrénotiser', description:`Personer och notismottagare väljs i Nimly Access Manager (${entryId}).`,
    triggers:[{trigger:'event', event_type:'nimly_access_event', event_data:{entry_id:entryId, lock_id:lockId, action:'unlock'}}],
    conditions:[{condition:'template', value_template:"{{ 'profile_id' in trigger.event.data and (trigger.event.data.get('notify_target') == 'persistent_notification.create' or trigger.event.data.get('notify_target', '') | regex_match('^notify[.]mobile_app_[a-z0-9_]+$')) }}"}],
    actions:[{action:'{{ trigger.event.data.notify_target }}', data:{title:'{{ trigger.event.data.lock_name }} upplåst',
      message:"{{ trigger.event.data.profile_name }} låste upp {{ trigger.event.data.lock_name }} {{ as_local(as_datetime(trigger.event.data.at)).strftime('%Y-%m-%d %H:%M:%S') }}."}}],
    mode:'queued', max:100
  };
}

test('opening the overview upgrades every original door rule in place without saving a recipient', async () => {
  const {panel, installed, writes, preferences} = setup();
  const front = '01M6Q0D7722W5YTYFSHENF8PX7';
  const back = 'back';
  const makeId = entry => 'nimly_access_unlock_' + entry;
  const states = panel._hass.states;
  for (const [door, lock] of [[front, 'huvudentre'], [back, '0x00000000000000bb']]) {
    const entity_id = 'automation.' + lock;
    states[entity_id] = {entity_id, state:door === front ? 'on' : 'off', attributes:{id:makeId(door)}};
    installed.set(makeId(door), {...originalRule(door, lock), trace:{stored_traces:8}});
  }
  panel._hass.callWS = async msg => {
    assert.equal(msg.type, 'nimly_access_manager/status');
    return {doors:[front, back].map(entry_id => ({entry_id}))};
  };
  await Panel.prototype.refresh.call(panel);
  assert.equal(panel.error, '');
  assert.equal(writes.length, 2);
  assert.equal(installed.size, 2);
  for (const rule of installed.values()) {
    assert.deepEqual(rule.triggers[0].event_data, {action:'unlock'});
    assert.match(rule.conditions[0].value_template, /notify\.familjens_telefoner/);
    assert.equal(rule.alias, 'Entrénotiser');
    assert.deepEqual(rule.trace, {stored_traces:8});
  }
  assert.equal(preferences.size, 0);
  await Panel.prototype.refresh.call(panel);
  assert.equal(writes.length, 2);
});

test('overview leaves foreign and edited rules alone and retries failed migrations', async () => {
  const {panel, installed, writes} = setup();
  panel._hass.callWS = async () => ({doors:[panel.data]});
  await Panel.prototype.refresh.call(panel);
  assert.equal(writes.length, 0);
  for (const owner of ['foreign', 'edited', 'house']) {
    const id = 'nimly_access_unlock_' + owner;
    const rule = originalRule(owner, 'huvudentre');
    if (owner === 'edited') rule.conditions.push({condition:'time', after:'08:00:00'});
    if (owner === 'foreign') rule.description = 'Min egen automation';
    const entity_id = 'automation.' + owner;
    panel._hass.states[entity_id] = {entity_id, state:'on', attributes:{id}};
    installed.set(id, rule);
  }
  const post = panel._hass.callApi;
  panel._hass.callApi = async () => { throw new Error('Temporary error'); };
  await Panel.prototype.refresh.call(panel);
  assert.match(panel.error, /automation.house/);
  assert.equal(panel.doors.length, 1);
  panel._hass.callApi = post;
  await Panel.prototype.refresh.call(panel);
  assert.equal(panel.error, '');
  assert.equal(writes.length, 1);
  assert.equal(installed.get('nimly_access_unlock_edited').conditions.length, 2);
  assert.equal(installed.get('nimly_access_unlock_foreign').description, 'Min egen automation');
});

test('the previous shared automation keeps its ID and settings when its description changes', async () => {
  const {panel, installed, writes, save, preferences} = setup();
  const id = 'nimly_access_unlock';
  await save('Anna', 'persistent_notification.create');
  const previous = {...installed.get(id), alias:'Mina dörrar',
    description:'Upplåsningar från alla dörrar. Mottagare väljs per person och dörr i Nimly Access Manager.',
    conditions:[{condition:'time', after:'08:00:00'}]};
  installed.set(id, previous);
  panel._hass.states['automation.nimly'] = {entity_id:'automation.nimly', state:'on', attributes:{id}};
  const callWS = panel._hass.callWS;
  panel._hass.callWS = async () => ({doors:[panel.data]});
  await Panel.prototype.refresh.call(panel);
  const updated = installed.get(id);
  assert.match(updated.description, /per person i Nimly Access Manager/);
  assert.deepEqual(updated, {...previous, description:updated.description});
  await Panel.prototype.refresh.call(panel);
  assert.equal(writes.length, 2);
  // An explicitly saved preference also recognizes a rule still carrying the old description.
  installed.set(id, previous);
  panel._hass.callWS = callWS;
  await save('Anna', 'notify.mobile_app_phone');
  assert.equal(preferences.get('Anna'), 'notify.mobile_app_phone');
  assert.equal(installed.size, 1);
});

test('family recipient is selectable as a notify service or entity and shows as unavailable if removed', () => {
  const {panel} = setup();
  const family = 'notify.familjens_telefoner';
  panel.dialog = {type:'notifications', profile:{name:'Anna'}, target:family};
  const select = /<option value="notify\.familjens_telefoner" selected>Familjens telefoner/;
  assert.match(panel.renderDialog(), /selected disabled>Familjens telefoner/);
  panel._hass.services.notify.familjens_telefoner = {};
  assert.match(panel.renderDialog(), select);
  delete panel._hass.services.notify.familjens_telefoner;
  panel._hass.services.notify.send_message = {};
  assert.doesNotMatch(panel.renderDialog(), select);
  panel._hass.states[family] = {entity_id:family, attributes:{}};
  assert.match(panel.renderDialog(), select);
  assert.doesNotMatch(panel.renderDialog(), /<option value="notify.send_message"/);
});

test('one notification control on the person works across doors and prompts for conflicting old recipients', async () => {
  const {panel, preferences} = setup();
  const phone = 'notify.mobile_app_phone';
  const anna = {id:'a', name:'Anna', user_id:3, unlock_notify_target:phone};
  const doors = ['front', 'back'].map(entry_id => ({...panel.data, entry_id, profiles:[{...anna, slot:3}]}));
  panel.overview = {people:[anna], doors};
  panel.expandedProfileId = anna.id;
  const edit = {dataset:{notifications:anna.id}};
  let select;
  panel.shadowRoot = {
    innerHTML:'',
    querySelectorAll: selector => selector === '[data-notifications]' ? [edit] : [],
    querySelector: selector => selector === '#notify-target' ? {addEventListener:(_event, fn) => { select = fn; }} : null
  };
  Panel.prototype.render.call(panel);
  const html = panel.shadowRoot.innerHTML;
  assert.equal((html.match(/data-notifications="a"/g) || []).length, 1);
  assert.ok(html.indexOf('data-notifications="a"') < html.indexOf('<summary>Åtkomstinställningar'));
  edit.onclick();
  assert.equal(panel.dialog.target, phone);
  assert.match(panel.renderDialog(), /alla dörrar som personen har eller får åtkomst till/);

  delete anna.unlock_notify_target;
  anna.legacy_unlock_notify_targets = {front:phone, back:'persistent_notification.create'};
  edit.onclick();
  assert.match(panel.renderDialog(), /data-save-notifications disabled/);
  await panel.saveNotifications();
  assert.equal(preferences.size, 0);
  select({target:{value:''}});
  assert.doesNotMatch(panel.renderDialog(), /data-save-notifications disabled/);
  await panel.saveNotifications();
  assert.equal(preferences.get('a'), '');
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

test('door overview combines independent readings and reacts to a missing contact', () => {
  const {panel} = setup();
  const id = 'binary_sensor.entre';
  const front = {...panel.data, lock_state:'locked', lock_summary:'Nimly visar låst', door_contact:{entity_id:id}};
  panel.overview = {doors:[front, {...panel.data, entry_id:'back', lock_name:'<Bakdörr>'}]};
  let renders = 0;
  panel.render = () => ++renders;
  const update = states => { panel.hass = {...panel._hass, states}; };
  update({[id]:{state:'on'}});
  const open = panel.renderDoorOverview();
  assert.match(open, /class="door-grid"><div class="door-tile door-alert"/);
  assert.match(open, /icon="mdi:door-open"/);
  assert.match(open, /Öppen · Låst/);
  assert.match(open, /Ingen dörrsensor · Låsstatus okänd/);
  assert.match(open, /&lt;Bakdörr&gt;/);
  update({[id]:{state:'on'}, 'sensor.light':{state:'45'}});
  assert.equal(renders, 1);
  update({[id]:{state:'off'}});
  assert.match(panel.renderDoorOverview(), /Stängd · Låst/);
  assert.match(panel.renderDoorOverview(), /class="door-grid"><div class="door-tile door-secure"/);
  assert.doesNotMatch(panel.renderDoorOverview(), /door-alert/);
  for (const states of [{[id]:{state:'unknown'}}, {[id]:{state:'unavailable'}}, {}]) {
    update(states);
    assert.match(panel.renderDoorOverview(), /Dörrläge okänt · Låst/);
    assert.match(panel.renderDoorOverview(), /class="door-grid"><div class="door-tile door-unknown"/);
  }
  panel.dialog = {type:'doorContact'};
  update({[id]:{state:'off'}});
  assert.equal(renders, 5);
});

test('door icons flag either known risk and require both readings to confirm a secure door', () => {
  const {panel} = setup();
  const id = 'binary_sensor.entre';
  panel.data.mqtt_device_id = 'mqtt-front';
  for (const [sensor, lock, tone, label] of [
    ['off', 'LOCK', 'secure', 'Stängd · Låst'],
    ['on', 'LOCKED', 'alert', 'Öppen · Låst'],
    ['off', 'UNLOCK', 'alert', 'Stängd · Upplåst'],
    [null, 'unlocked', 'alert', 'Ingen dörrsensor · Upplåst'],
    ['unavailable', 'UNLOCKED', 'alert', 'Dörrläge okänt · Upplåst'],
    ['on', undefined, 'alert', 'Öppen · Låsstatus okänd'],
    ['off', 'JAMMED', 'alert', 'Stängd · Låset har fastnat'],
    ['off', 'NOT_FULLY_LOCKED', 'alert', 'Stängd · Inte helt låst'],
    ['off', 'UNKNOWN', 'unknown', 'Stängd · Låsstatus okänd'],
    [null, 'locked', 'unknown', 'Ingen dörrsensor · Låst']
  ]) {
    panel.data.door_contact = sensor ? {entity_id:id} : {};
    panel._hass.states = sensor ? {[id]:{state:sensor}} : {};
    panel.data.lock_state = lock;
    const tile = panel.renderDoorOverview();
    assert.ok(tile.includes(`class="door-tile door-${tone}"`), label);
    assert.ok(tile.includes(`class="door-status">${label}</span>`), label);
    assert.ok(tile.includes(`aria-label="Kontor, ${label}. Öppna MQTT-enheten"`));
    const icon = sensor === 'on' ? 'mdi:door-open' : sensor === 'off' ? 'mdi:door-closed' : 'mdi:door';
    assert.ok(tile.includes(`icon="${icon}"`));
  }
  panel.data.door_contact = {entity_id:id};
  panel._hass.states = {[id]:{state:'off'}};
  Object.assign(panel.data, {inventory_received:true, present:false, lock_state:'locked'});
  assert.match(panel.renderDoorOverview(), /door-tile door-unknown/);
});

test('each door links to its own MQTT device and has a separate settings button', () => {
  const {panel} = setup();
  panel.overview = {doors:[
    {...panel.data, mqtt_device_id:'mqtt-front'},
    {...panel.data, entry_id:'back', lock_name:'<Bakdörr>', mqtt_device_id:'mqtt-back'},
    {...panel.data, entry_id:'garage', lock_name:'Garage', mqtt_device_id:null}
  ]};
  const [front, back, garage] = panel.renderDoorOverview().split('<div class="door-tile ').slice(1);
  for (const [tile, deviceId, entry, name] of [
    [front, 'mqtt-front', 'house', 'Kontor'], [back, 'mqtt-back', 'back', '&lt;Bakdörr&gt;']
  ]) {
    assert.ok(tile.includes(`href="/config/devices/device/${deviceId}"`));
    assert.match(tile, /<a [^>]+>\s*<span class="door-symbol"[^]*?<\/a>\s*<button /);
    assert.ok(tile.includes(`data-edit-contact="${entry}"`));
    assert.ok(tile.includes(`aria-label="Sensor- och notisinställningar för ${name}"`));
    assert.match(tile, /icon="mdi:cog-outline"/);
  }
  assert.doesNotMatch(garage, /href=/);
  assert.match(garage, /Enhetslänk saknas/);
  assert.match(garage, /<button [^>]*data-edit-contact="garage"/);
});

test('ordinary door clicks route inside Home Assistant, while modified clicks use the link', () => {
  const {panel} = setup();
  const links = ['front', 'back'].map(id => ({pathname:'/config/devices/device/' + id}));
  const paths = [], events = [];
  Object.assign(panelWindow, {
    location:{pathname:'/nimly-access', search:'', hash:''},
    history:{pushState:(_state, _title, path) => paths.push(path)},
    dispatchEvent:event => events.push(event.type)
  });
  panel.shadowRoot = {querySelectorAll:s => s === 'a.door-main' ? links : [], querySelector:() => null};
  panel.bindEvents();
  for (const link of links) link.onclick({button:0, preventDefault() {}});
  links[1].onclick({button:0, metaKey:true, preventDefault:assert.fail});
  assert.deepEqual(paths, links.map(link => link.pathname));
  assert.deepEqual(events, ['location-changed', 'location-changed']);
});

test('selecting a sensor, enabling a reminder and disconnecting use the chosen door', () => {
  const {panel} = setup();
  const id = 'binary_sensor.back';
  panel.overview = {doors:[panel.data, {...panel.data, entry_id:'back', lock_name:'Groventré'}]};
  panel._hass.entities = {
    'lock.back':{entity_id:'lock.back', platform:'mqtt', device_id:'mqtt-back'},
    'lock.other':{entity_id:'lock.other', platform:'zha', device_id:'zha-other'},
    [id]:{entity_id:id, platform:'mqtt', device_id:'sensor-back'},
  };
  panel._hass.states = {
    [id]:{entity_id:id, attributes:{device_class:'window', friendly_name:'<Dörrkontakt>'}},
    'binary_sensor.motion':{entity_id:'binary_sensor.motion', attributes:{device_class:'motion'}}
  };
  const edit = {dataset:{editContact:'back'}};
  const handlers = {};
  const controls = ['#door-mqtt-device','#door-contact','#door-target','#door-delay','[data-contact-form]'];
  panel.shadowRoot = {
    querySelectorAll: selector => selector === '[data-edit-contact]' ? [edit] : [],
    querySelector: selector => controls.includes(selector)
      ? {addEventListener:(_event, fn) => { handlers[selector] = fn; }} : null
  };
  let command;
  panel.run = msg => { command = {...msg}; };
  panel.bindEvents();
  edit.onclick();
  assert.match(panel.renderDialog(), /Dörrinställningar för Groventré/);
  assert.match(panel.renderDialog(), /Automatiskt/);
  assert.doesNotMatch(panel.renderDialog(), /zha-other|sensor-back/);
  handlers['#door-mqtt-device']({target:{value:'mqtt-back'}});
  assert.match(panel.renderDialog(), /value="mqtt-back" selected>lock.back/);
  assert.match(panel.renderDialog(), /&lt;Dörrkontakt&gt;/);
  assert.doesNotMatch(panel.renderDialog(), /binary_sensor.motion|id="door-target"/);
  handlers['#door-contact']({target:{value:id}});
  assert.match(panel.renderDialog(), /<option value="" selected>Avstängd/);
  handlers['#door-target']({target:{value:'notify.mobile_app_phone'}});
  assert.match(panel.renderDialog(), /id="door-delay"[^>]+value="5"/);
  handlers['#door-delay']({target:{value:'8'}});
  handlers['[data-contact-form]']({preventDefault() {}});
  assert.deepEqual(command, {type:'nimly_access_manager/door_contact', entry_id:'back', entity_id:id,
    mqtt_link_device_id:'mqtt-back', target:'notify.mobile_app_phone', delay_minutes:8});
  delete panel._hass.states[id];
  assert.match(panel.renderDialog(), /binary_sensor.back \(otillgänglig\)/);
  handlers['#door-contact']({target:{value:''}});
  handlers['[data-contact-form]']({preventDefault() {}});
  assert.equal(command.entity_id, '');
  assert.equal(command.target, '');
});

test('a Code thumbturn recipient is independent of the contact and absent on Code Pro', () => {
  const {panel} = setup();
  const front = {...panel.data, model:'NimlyCodePRO', thumbturn_notify_target:null};
  const back = {...panel.data, entry_id:'back', model:'NimlyCode', thumbturn_notify_target:'notify.mobile_app_phone'};
  panel.overview = {doors:[front, back]};
  const edits = [front, back].map(door => ({dataset:{editContact:door.entry_id}}));
  const handlers = {};
  panel.shadowRoot = {
    querySelectorAll: selector => selector === '[data-edit-contact]' ? edits : [],
    querySelector: selector => ['#thumbturn-target','[data-contact-form]'].includes(selector)
      ? {addEventListener:(_event, fn) => { handlers[selector] = fn; }} : null
  };
  let saved;
  panel.run = msg => { saved = msg; };
  panel.bindEvents();
  edits[0].onclick();
  assert.doesNotMatch(panel.renderDialog(), /thumbturn-target/);
  edits[1].onclick();
  assert.match(panel.renderDialog(), /Notis vid upplåsning med vredet inifrån.*value="notify.mobile_app_phone" selected/);
  handlers['#thumbturn-target']({target:{value:''}});
  handlers['[data-contact-form]']({preventDefault() {}});
  assert.equal(saved.entry_id, 'back');
  assert.equal(saved.thumbturn_notify_target, '');
  assert.equal(saved.entity_id, '');
});

test('inside thumbturns are separate from unidentified PINs and Code Pro events', () => {
  const {panel} = setup();
  const row = {at:'2026-12-01T10:00:00Z', profile_id:null, user_slot:null};
  panel.overview = {doors:[
    {...panel.data, lock_name:'Groventré', unlock_history:[{...row,method:'thumbturn'}, {...row,method:'keypad',user_slot:4}]},
    {...panel.data, lock_name:'Huvudentré', unlock_history:[{...row,method:'unattributed'}]}
  ]};
  panel.historyPerson = 'thumbturn';
  const thumbturns = panel.renderHistory();
  assert.match(thumbturns, /<td>–<\/td><td>Groventré<\/td><td>Vred inifrån<\/td><td>–<\/td>/);
  assert.doesNotMatch(thumbturns, /Okänd användare|Huvudentré|<td>PIN/);
  panel.historyPerson = 'unknown';
  const unknown = panel.renderHistory();
  assert.match(unknown, /<td>Okänd användare<\/td><td>Groventré<\/td><td>PIN/);
  assert.match(unknown, /<td>Okänd användare<\/td><td>Huvudentré<\/td><td>Ej identifierad/);
  assert.doesNotMatch(unknown, /<td>Vred inifrån/);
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

test('one person filter covers both doors and never dates a current slot lookup back to an old unlock', () => {
  const {panel} = setup();
  const at = '2026-11-30T22:30:09Z';
  const row = {at, method:'keypad', user_slot:3, profile_id:null, profile_name:null};
  const ref = {id:'j', name:'<Johan>', source:'door'};
  const front = {...panel.data, lock_name:'Huvudentré', unlock_history:[{...row, profile_id:'j', profile_name:'Johan'}]};
  const back = {...panel.data, lock_name:'Groventré', unlock_history:[
    {...row, pin_reference:ref}, {...row, current_pin_reference:{...ref, name:'Dagens ägare'}}]};
  panel.overview = {people:[{id:'j', name:'Johan'}], doors:[front, back]};
  panel.historyPerson = 'j';
  let html = panel.renderHistory();
  assert.match(html, /<td>Johan<\/td><td>Huvudentré/);
  assert.match(html, /&lt;Johan&gt;<br><small>Tilldelad PIN-plats · ej kvitterad<\/small><\/td><td>Groventré/);
  assert.doesNotMatch(html, /Dagens ägare|<Johan>/);
  panel.historyPerson = '';
  back.unlock_history[0].pin_reference = {...ref, source:'directory'};
  html = panel.renderHistory();
  assert.match(html, /Matchar appens användar-ID · PIN-koppling saknas på dörren/);
  assert.match(html, /Okänd vid upplåsningen<br><small>PIN-platsen tillhör i dag Dagens ägare/);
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

test('PIN confirmation appears only when the lock reply is still missing after the wait', () => {
  const {panel} = setup();
  panel.bindEvents = () => {};
  panel.shadowRoot = {innerHTML:'', querySelector:() => null, querySelectorAll:() => []};
  const render = () => {
    Panel.prototype.render.call(panel);
    return panel.shadowRoot.innerHTML;
  };
  panel.data.pin_status = {state:'awaiting_ack', kind:'add', slot:3};
  assert.match(render(), /Programmering av PIN på plats 003/);
  assert.doesNotMatch(render(), /data-verify=/);
  panel.data.pin_status.state = 'uncertain_timeout';
  panel.data.pin_blocked = true;
  panel.data.pin_verify_wait = 74;
  assert.match(render(), /cirka 74 s/);
  assert.doesNotMatch(render(), /data-verify=/);
  panel.data.pin_verify_wait = 0;
  assert.match(render(), /data-verify="yes">Koden låser upp/);
  panel.data.pin_status.kind = 'delete';
  assert.match(render(), /data-verify="yes">Koden avvisas/);
  panel.data.pin_status.state = 'acknowledged';
  panel.data.pin_blocked = false;
  assert.doesNotMatch(render(), /data-verify=|kvittens saknas/);
});

test('profile sections keep independent open states across refreshes, profiles and locks', async () => {
  const {panel} = setup();
  const profiles = [{id:'a', name:'Anna', slot:3}, {id:'b', name:'Bo', slot:4}];
  const status = {...panel.data, profiles};
  const garage = {...status, entry_id:'garage', lock_name:'Garage'};
  panel._hass.callWS = async () => ({...status, people:profiles, doors:[status, garage]});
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
  const titles = ['Tekniska detaljer', 'Avancerat – äldre PIN'];
  const openStates = (door = 'house') => titles.map(title => sections.get(door + ':' + title).open);
  await panel.refresh();
  panel.toggleProfile('a');
  assert.deepEqual(openStates(), [false, false]);
  for (const title of titles) sections.get('house:' + title).open = true;
  await panel.refresh();
  assert.deepEqual(openStates(), [true, true]);
  sections.get('house:Tekniska detaljer').open = false;
  await panel.refresh();
  assert.deepEqual(openStates(), [false, true]);
  panel.toggleProfile('b');
  assert.deepEqual(openStates(), [false, false]);
  panel.toggleProfile('a');
  assert.deepEqual(openStates(), [false, true]);
  assert.deepEqual(openStates('garage'), [false, false]);
});

test('the lock picker shows the Zigbee2MQTT publish filter even after all locks have been added', () => {
  const {panel} = setup();
  panel.dialog = {type:'devices'};
  panel.overview = {inventory_received:true, available_devices:[{friendly_name:'Garage', model_id:'NimlyCode',
    ieee_address:'0x00000000000000bb', source_entry_id:'house'}]};
  const picker = panel.renderDialog();
  assert.ok(picker.includes('data-add-device="0x00000000000000bb"'));
  assert.ok(picker.includes('^last_used_pin_code$'));
  assert.ok(picker.includes('Filtered publish attributes (filtered_attributes)'));
  panel.overview.available_devices = [];
  assert.ok(panel.renderDialog().includes('^last_used_pin_code$'));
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
  panel.shadowRoot = {innerHTML:'', querySelector:() => null, querySelectorAll:() => []};
  Panel.prototype.render.call(panel);
  assert.match(panel.shadowRoot.innerHTML, /role="status">Garage har lagts till\./);
  assert.ok(panel.shadowRoot.innerHTML.includes('^last_used_pin_code$'));
  assert.deepEqual(calls, [
    {type:'nimly_access_manager/status', overview:true},
    {type:'nimly_access_manager/device_add', entry_id:'house', ieee_address:'0x00000000000000bb'},
    {type:'nimly_access_manager/status', overview:true}
  ]);
});

test('a person can exist alone and program the same ID on a newly added door', async () => {
  const {panel} = setup();
  const anna = {id:'a', name:'Anna', category:'family', user_id:3};
  const front = {...panel.data, model:'NimlyCodePRO', supported:true, supports_pin:true, profiles:[{...anna,slot:3,managed:true}]};
  const back = {...front, entry_id:'back', lock_name:'Groventré', model:'NimlyCode', profiles:[]};
  panel.data = front;
  panel.overview = {people:[anna], doors:[]};
  panel.expandedProfileId = 'a';
  panel.bindEvents = () => {};
  panel.shadowRoot = {innerHTML:'', querySelector:() => null, querySelectorAll:() => []};
  Panel.prototype.render.call(panel);
  assert.match(panel.shadowRoot.innerHTML, /Användar-ID 003/);
  assert.match(panel.shadowRoot.innerHTML, /Ingen aktiv access/);
  assert.match(panel.shadowRoot.innerHTML, /data-notifications="a"/);
  panel.openEditor('a');
  assert.doesNotMatch(panel.renderDialog(), /data-profile-door|checkbox/);
  panel.overview.doors = [front, back];
  panel.dialog = null;
  Panel.prototype.render.call(panel);
  const html = panel.shadowRoot.innerHTML;
  assert.equal((html.match(/class="person-name">Anna/g) || []).length, 1);
  assert.match(html, /data-grant="pin"/);
  assert.doesNotMatch(html, /Ingen tilldelad plats|Lägg till dörr/);
  panel.dialog = {type:'chooseDoor', profile:anna, method:'pin'};
  assert.match(panel.renderDialog(), /data-credential-door="back">Groventré/);
  assert.doesNotMatch(panel.renderDialog(), /data-credential-door="house"/);
  panel.selectCredentialDoor('back');
  assert.equal(panel.dialog.type, 'pin');
  assert.equal(panel.dialog.profile.slot, 3);
  assert.equal(panel.data.entry_id, 'back');
  assert.deepEqual(panel.credentialDoors('fingerprintsensor').map(d => d.entry_id), ['house']);
  panel.openEditor('a');
  const fields = {'#profile-name':'Anna', '#profile-category':'family'};
  panel.shadowRoot.querySelector = key => ({value:fields[key] || ''});
  let command;
  panel._hass.callWS = async msg => { command = msg; return {user_id:3,profile_id:'a'}; };
  panel.saveProfile();
  await Promise.resolve();
  assert.equal(command.profile_id, 'a');
  assert.equal(command.entry_id, undefined);
  assert.equal(command.entry_ids, undefined);
});

test('create a tag for the person, then guide each door under the same tag', async () => {
  const {panel} = setup();
  const owner = {id:'b', name:'Bobi', category:'family', user_id:31, tags:[]};
  const front = {...panel.data, model:'NimlyCodePRO', supported:true, lock_name:'Huvudentré'};
  const back = {...front, entry_id:'back', lock_name:'Groventré', model:'NimlyCode', profiles:[]};
  const tag = {id:'green', label:'Grön <ring>'};
  const row = {id:'grant', tag_id:tag.id, label:tag.label, slot:200, profile_id:'b', state:'reserved'};
  panel.data = front;
  panel.overview = {people:[owner], doors:[]};
  panel.expandedProfileId = owner.id;
  panel.bindEvents = () => {};
  panel.shadowRoot = {innerHTML:'', querySelector:() => null, querySelectorAll:() => []};
  const render = () => { Panel.prototype.render.call(panel); return panel.shadowRoot.innerHTML; };
  assert.match(render(), /data-new-tag="b"/);
  assert.doesNotMatch(render(), /Koppla befintlig bricka|data-rfid-link/);
  const calls = [];
  panel._hass.callWS = async msg => {
    calls.push({...msg});
    if (msg.type.endsWith('/tag_create')) { owner.tags.push(tag); return tag; }
    back.profiles = [{...owner, slot:31, rfid_tags:[row]}];
    return row;
  };
  panel.dialog = {type:'newTag', profile:owner, id:tag.id, label:tag.label};
  assert.match(panel.renderDialog(), /En RFID-plats reserveras när du väljer dörr/);
  await panel.saveTag();
  assert.deepEqual(calls[0], {type:'nimly_access_manager/tag_create', profile_id:'b', tag_id:'green', label:tag.label});
  assert.equal(panel.dialog, null);
  assert.match(render(), /Ingen dörr tilldelad/);
  panel.overview.doors = [front, back];
  assert.match(render(), /data-tag-door="green"/);
  panel.dialog = {type:'chooseDoor', profile:owner, method:'rfid', tag};
  await panel.selectCredentialDoor('back');
  assert.deepEqual(calls[1], {type:'nimly_access_manager/enroll', entry_id:'back', profile_id:'b', method:'rfid', tag_id:'green'});
  assert.match(panel.renderDialog(), /Grön &lt;ring&gt; · plats 200/);
  assert.match(panel.renderDialog(), /användarplats <b>200<\/b>/);
  panel.dialog = null;
  assert.match(render(), /Groventré<\/td><td>200<\/td>\s*<td>Reserverad/);
  assert.doesNotMatch(render(), /data-remove-tag/);
  assert.deepEqual(panel.credentialDoors('rfid', 'b', 'green').map(d => d.entry_id), ['house']);
  front.profiles = [{...owner, slot:31, rfid_tags:[{...row, id:'other', slot:100, state:'verified'}]}];
  const html = render();
  assert.equal((html.match(/<strong>Grön &lt;ring&gt;<\/strong>/g) || []).length, 1);
  assert.match(html, /Huvudentré<\/td><td>100<\/td>\s*<td>Verifierad med provupplåsning/);
  assert.match(html, /data-guide="other"[^>]*>Hantera/);
  assert.doesNotMatch(html, /data-tag-door=|<ring>/);
  panel.data = front;
  const legacy = front.profiles[0].rfid_tags[0];
  legacy.state = 'reserved';
  panel.dialog = {type:'doorGuide', profileId:'b', method:'rfid', row:legacy};
  assert.match(panel.renderDialog(), /<b>#03<\/b>, sedan <b>100<\/b>/);
  assert.match(panel.renderDialog(), /data-enrollment-change="ready"/);
  panel.data = back;
  row.state = 'slot_occupied';
  panel.dialog.row = row;
  const conflict = panel.renderDialog();
  assert.match(conflict, /Plats 200 är upptagen/);
  assert.match(conflict, /data-enrollment-change="reassign"/);
  assert.doesNotMatch(conflict, /data-enrollment-change="ready"|data-rfid-revoke/);
});

test('an existing physical slot stays manageable when adding the same tag on another door', () => {
  const {panel} = setup();
  const tag = {id:'green', label:'nyckelbricka grön'};
  const owner = {id:'a', name:'Anna', user_id:3, category:'family', tags:[tag]};
  const link = {id:'green', label:tag.label, slot:100, state:'linked_unverified'};
  const front = {...panel.data, lock_name:'Huvudentré', model:'NimlyCodePRO', supported:true,
    profiles:[{...owner, rfid_tags:[link]}]};
  const back = {...front, entry_id:'back', lock_name:'Groventré', profiles:[]};
  panel.data = front;
  panel.overview = {people:[owner], doors:[front, back]};
  panel.expandedProfileId = owner.id;
  panel.bindEvents = () => {};
  panel.shadowRoot = {innerHTML:'', querySelector:() => null, querySelectorAll:() => []};
  const render = () => { Panel.prototype.render.call(panel); return panel.shadowRoot.innerHTML; };
  const html = render();
  assert.match(html, /Huvudentré<\/td><td>100<\/td>\s*<td>Ingen bekräftad provupplåsning/);
  assert.match(html, /data-guide="green"[^>]*>Hantera/);
  assert.match(html, /data-tag-door="green"/);
  assert.deepEqual(panel.credentialDoors('rfid', owner.id, 'green').map(d => d.entry_id), ['back']);
  assert.equal(panel.credentialDoors('rfid', owner.id, 'other').length, 2);
  panel.dialog = {type:'doorGuide', profileId:owner.id, method:'rfid', row:link};
  assert.match(panel.renderDialog(), /Prova brickan i Huvudentré/);
  link.state = 'slot_occupied';
  assert.match(panel.renderDialog(), /data-enrollment-change="cancel"/);
  assert.doesNotMatch(panel.renderDialog(), /data-enrollment-change="release"|data-rfid-revoke/);
  link.state = 'revoked';
  panel.dialog = null;
  const cleared = render();
  assert.match(cleared, /data-tag-door="green"/);
  assert.doesNotMatch(cleared, /guide för platsbyte/);
});

test('a pending fingerprint on the PIN slot opens a recovery guide, then uses its replacement', async () => {
  const {panel} = setup();
  const method = 'fingerprintsensor';
  const row = {id:'old', profile_id:'a', label:'Tumme', slot:3, state:'reserved', slot_conflict:true};
  const profile = {id:'a', name:'Anna', slot:3, user_id:3, managed:true, fingerprints:[row]};
  panel.data = {...panel.data, model:'NimlyCodePRO', profiles:[profile]};
  panel.dialog = {type:'doorGuide', profileId:'a', method, row};
  const guide = panel.renderDialog();
  assert.match(guide, /Plats 003 är upptagen/);
  assert.match(guide, /data-enrollment-change="reassign">Välj ny plats/);
  assert.doesNotMatch(guide, /#04|data-enrollment-change="ready"/);
  const button = {dataset:{enrollmentChange:'reassign'}};
  panel.shadowRoot = {querySelector:() => null, querySelectorAll:s => s === '[data-enrollment-change]' ? [button] : []};
  panel.bindEvents();
  const calls = [];
  panel._hass.callWS = async msg => {
    calls.push({...msg});
    const replacement = {...row, id:'new', slot:51, slot_conflict:false};
    profile.fingerprints = [replacement];
    return replacement;
  };
  const previous = panelWindow.confirm;
  try {
    panelWindow.confirm = () => false;
    await button.onclick();
    assert.equal(calls.length, 0);
    panelWindow.confirm = () => true;
    await button.onclick();
    assert.deepEqual(calls, [{type:'nimly_access_manager/enrollment_change', entry_id:'house', method,
      credential_id:'old', operation:'reassign', confirm_slot_empty:true}]);
    assert.match(panel.renderDialog(), /<b>#04<\/b>, sedan <b>051<\/b>/);
  } finally { panelWindow.confirm = previous; }
});

test('retrying the same fingerprint form keeps its request ID and a new finger gets another', () => {
  const {panel} = setup();
  const profile = {id:'a', name:'Anna', user_id:3};
  const method = 'fingerprintsensor';
  panel.data = {...panel.data, model:'NimlyCodePRO', supported:true};
  panel.overview = {people:[profile], doors:[panel.data]};
  let submit;
  const reserve = {addEventListener:(_event, listener) => { submit = listener; }};
  panel.shadowRoot = {querySelector:s => s === '[data-reserve]' ? reserve : s === '#physical-label' ? {value:'Tumme'} : null,
    querySelectorAll:() => []};
  const calls = [];
  panel.run = command => calls.push({...command});
  const open = () => {
    panel.dialog = {type:'chooseDoor', profile, method};
    panel.selectCredentialDoor('house');
    panel.bindEvents();
  };
  open();
  submit();
  submit();
  open();
  submit();
  assert.match(calls[0].request_id, /^[0-9a-f]{32}$/);
  assert.deepEqual(calls[0], calls[1]);
  assert.notEqual(calls[0].request_id, calls[2].request_id);
});
