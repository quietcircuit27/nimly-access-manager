/* Nimly Access Manager */
const escapeHtml = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));

// The lock uses Europe/Stockholm; never use the browser device time zone for wall-clock fields.
function stockholmNowParts() {
  const parts = Object.fromEntries(new Intl.DateTimeFormat('sv-SE', {
    timeZone:'Europe/Stockholm', year:'numeric', month:'2-digit', day:'2-digit',
    hour:'2-digit', minute:'2-digit', hourCycle:'h23'
  }).formatToParts(new Date()).filter(p=>p.type!=='literal').map(p=>[p.type,p.value]));
  return {date:`${parts.year}-${parts.month}-${parts.day}`, hour:parts.hour, minute:parts.minute};
}
function renderDateTimeParts(prefix, value, title) {
  const [date='', clock=''] = (value || '').split('T');
  const [hour='', minute=''] = clock.split(':');
  const hours = Array.from({length:24},(_,i)=>String(i).padStart(2,'0'));
  const minutes = Array.from({length:60},(_,i)=>String(i).padStart(2,'0'));
  const options = (values, selected, label) => `<option value="">${label}</option>` +
    values.map(x=>`<option value="${x}" ${selected===x?'selected':''}>${x}</option>`).join('');
  return `<fieldset class="dateparts"><legend>${title} (Stockholm)</legend>
    <label>Datum<input id="${prefix}-date" data-datetime-part="${prefix}" type="date" value="${escapeHtml(date)}"></label>
    <label>Timme<select id="${prefix}-hour" data-datetime-part="${prefix}">${options(hours,hour,'Timme')}</select></label>
    <label>Minut<select id="${prefix}-minute" data-datetime-part="${prefix}">${options(minutes,minute,'Minut')}</select></label>
    <button type="button" data-use-now="${prefix}">Använd nu</button>
  </fieldset>`;
}
// Complete only missing fields, preserving every date/hour/minute explicitly picked by the user.
function completeDateTimeParts(root, prefix, now=stockholmNowParts()) {
  for (const part of ['date','hour','minute']) {
    const input=root.querySelector(`#${prefix}-${part}`);
    if(input && !input.value) input.value=now[part];
  }
}
function readDateTimeParts(root,prefix) {
  const date=root.querySelector(`#${prefix}-date`)?.value || '';
  const hour=root.querySelector(`#${prefix}-hour`)?.value || '';
  const minute=root.querySelector(`#${prefix}-minute`)?.value || '';
  // Preserve the old behavior: completely blank start means 'now at save' in backend.
  if(!date && !hour && !minute) return '';
  if(!date || !hour || !minute) throw new Error('Datum och tid måste vara fullständiga.');
  return `${date}T${hour}:${minute}`;
}

const methodLabel = (method) => method === 'rfid' ? 'Bricka' : 'Fingeravtryck';
const padSlot = (slot) => String(slot).padStart(3, '0');
const pendingCredential = (row) => ['reserved', 'awaiting_unlock', 'slot_occupied'].includes(row.state);
function hasOlderTagSlot(profile, tagId) {
  return profile?.rfid_tags?.some(row => row.state !== 'revoked' && (row.tag_id ?? row.id) === tagId && row.slot !== profile.user_id);
}
function physicalRows(profile) {
  return [...(profile.rfid_tags || []).map(r => ({...r, method:'rfid'})),
          ...(profile.fingerprints || []).map(r => ({...r, method:'fingerprintsensor'}))]
    .filter(r => r.state !== 'revoked');
}

const persistentTarget = 'persistent_notification.create';
const familyTarget = 'notify.familjens_telefoner';
const mobileTarget = /^notify\.mobile_app_[a-z0-9_]+$/;
const unlockMethods = {keypad:'PIN', rfid:'RFID-bricka', fingerprintsensor:'Fingeravtryck',
  zigbee:'Zigbee', self:'Låset', unattributed:'Ej identifierad', unknown:'Okänd'};
const doorLockWarnings = {unlock:'Upplåst', unlocked:'Upplåst', not_fully_locked:'Inte helt låst', jammed:'Låset har fastnat'};
const lastPinFilterHint = 'Öppna låsets inställningar i Zigbee2MQTT. Lägg till ^last_used_pin_code$ under '
  + 'Filtered publish attributes (filtered_attributes) och spara. Då får Home Assistant nya statusmeddelanden '
  + 'utan den senast använda PIN-koden.';
const expiryEventLabels = {
  armed: 'Återkallelse schemalagd',
  due: 'Sluttiden nådd',
  dispatch_started: 'Radering påbörjad',
  publish_accepted: 'Raderingskommando skickat via MQTT',
  acknowledged: 'Låset kvitterade PIN-raderingen',
  publish_uncertain: 'Osäkert om kommandot skickades',
  submit_blocked: 'Raderingen kunde inte slutföras',
  dispatch_exception: 'Fel när kommandot skulle skickas',
  timeout: 'Kvittens från låset uteblev',
  restart_uncertain: 'Okänt resultat efter omstart',
  manual_checked_active: 'Manuell kontroll – koden fungerar fortfarande',
  manual_checked_revoked: 'Manuell kontroll – koden har slutat fungera',
  cancelled: 'Schemalagd återkallelse avbruten',
  cleared: 'Ärendet avslutat'
};
const sharedRuleId = 'nimly_access_unlock';
const previousUnlockDescription = 'Upplåsningar från alla dörrar. Mottagare väljs per person och dörr i Nimly Access Manager.';
function targetLabel(target) {
  if (target === persistentTarget) return 'Notis i Home Assistant';
  if (target === familyTarget) return 'Familjens telefoner (notify.familjens_telefoner)';
  return target.replace(/^notify[.]mobile_app_/, '').replaceAll('_', ' ');
}

function notificationTargets(hass) {
  const notify = hass.services.notify || {};
  const targets = ['', persistentTarget];
  if (notify.familjens_telefoner || (hass.states[familyTarget] && notify.send_message)) targets.push(familyTarget);
  return targets.concat(Object.keys(notify).map(key => 'notify.' + key).filter(key => mobileTarget.test(key)).sort());
}

function notificationOptions(hass, selected) {
  const targets = notificationTargets(hass);
  const options = targets.map(target => `<option value="${escapeHtml(target)}" ${target === selected?'selected':''}>${escapeHtml(target ? targetLabel(target) : 'Avstängd')}</option>`);
  if (selected && !targets.includes(selected)) {
    options.push(`<option value="${escapeHtml(selected)}" selected disabled>${escapeHtml(targetLabel(selected))} (otillgänglig)</option>`);
  }
  return options.join('');
}

function mqttLockOptions(hass, selected) {
  const devices = new Map();
  for (const entity of Object.values(hass.entities || {})) {
    if (entity.platform !== 'mqtt' || !entity.entity_id.startsWith('lock.') || !entity.device_id || devices.has(entity.device_id)) continue;
    const name = hass.states[entity.entity_id]?.attributes?.friendly_name;
    devices.set(entity.device_id, name ? name + ' · ' + entity.entity_id : entity.entity_id);
  }
  const options = ['<option value="">Automatiskt</option>'];
  for (const [id, label] of [...devices].sort((a, b) => a[1].localeCompare(b[1], 'sv'))) {
    options.push(`<option value="${escapeHtml(id)}" ${id === selected ? 'selected' : ''}>${escapeHtml(label)}</option>`);
  }
  if (selected && !devices.has(selected)) options.push(`<option value="${escapeHtml(selected)}" selected>Tidigare valt lås (otillgängligt)</option>`);
  return options.join('');
}

const unlockMessage = "{{ trigger.event.data.profile_name }} låste upp {{ trigger.event.data.lock_name }} {{ as_local(as_datetime(trigger.event.data.at)).strftime('%Y-%m-%d %H:%M:%S') }}.";
function unlockAutomation() {
  return {
    alias: 'Nimly Access – notis vid upplåsning',
    description: 'Upplåsningar från alla dörrar. Mottagare väljs per person i Nimly Access Manager.',
    triggers: [{trigger:'event', event_type:'nimly_access_event', event_data:{action:'unlock'}}],
    conditions: [{condition:'template', value_template:
      `{{ trigger.event.data.get('profile_id') and trigger.event.data.get('entry_id') and (trigger.event.data.get('notify_target') in ['${persistentTarget}', '${familyTarget}'] or trigger.event.data.get('notify_target', '') | regex_match('^notify[.]mobile_app_[a-z0-9_]+$')) }}`},
      {condition:'template', alias:'En notis per upplåsning även om flera äldre Nimly-automationer finns', value_template:
        `{% set ids = states.automation | selectattr('attributes.id', 'defined') | map(attribute='attributes.id') | select('string') | select('match', '^${sharedRuleId}(_.+)?$') | sort(case_sensitive=true) | list %}
{% set previous = '${sharedRuleId}_' ~ trigger.event.data.entry_id %}
{{ this.attributes.id == (previous if previous in ids else ids | first | default(none)) }}`}],
    actions: [{if:[{condition:'template', value_template:`{{ trigger.event.data.notify_target == '${familyTarget}' and '${familyTarget}' in states.notify | map(attribute='entity_id') }}`}],
      then:[{action:'notify.send_message', target:{entity_id:familyTarget}, data:{message:unlockMessage}}],
      else:[{action:'{{ trigger.event.data.notify_target }}', data:{title:'{{ trigger.event.data.lock_name }} upplåst', message:unlockMessage}}]}],
    mode:'queued', max:100
  };
}

function unlockAutomationStates(hass) {
  return Object.values(hass.states).filter(entity => entity.entity_id?.startsWith('automation.')
    && typeof entity.attributes.id === 'string'
    && (entity.attributes.id === sharedRuleId || entity.attributes.id.startsWith(sharedRuleId + '_')))
    .sort((a, b) => a.attributes.id < b.attributes.id ? -1 : 1);
}

function isOriginalDoorRule(config, entryId) {
  const triggers = config.triggers ?? config.trigger;
  const conditions = config.conditions ?? config.condition;
  const actions = config.actions ?? config.action;
  const event = triggers?.[0];
  const filter = conditions?.[0];
  const send = actions?.[0];
  const template = value => typeof value === 'string' ? value.trim().replace(/\s+/g, ' ') : '';
  return triggers?.length === 1 && (event?.trigger ?? event?.platform) === 'event'
    && event.event_type === 'nimly_access_event' && event.event_data?.entry_id === entryId
    && event.event_data.action === 'unlock' && typeof event.event_data.lock_id === 'string'
    && Object.keys(event.event_data).length === 3 && Object.keys(event).length === 3
    && conditions?.length === 1 && filter?.condition === 'template' && Object.keys(filter).length === 2
    && template(filter.value_template) === "{{ 'profile_id' in trigger.event.data and (trigger.event.data.get('notify_target') == 'persistent_notification.create' or trigger.event.data.get('notify_target', '') | regex_match('^notify[.]mobile_app_[a-z0-9_]+$')) }}"
    && actions?.length === 1 && (send?.action ?? send?.service) === '{{ trigger.event.data.notify_target }}'
    && Object.keys(send).length === 2 && Object.keys(send.data ?? {}).length === 2
    && send.data.title === '{{ trigger.event.data.lock_name }} upplåst'
    && template(send.data.message) === unlockMessage;
}

async function updateUnlockAutomation(hass, id, {create = false, legacyOnly = false} = {}) {
  const path = 'config/automation/config/' + encodeURIComponent(id);
  const rule = unlockAutomation();
  const response = await hass.fetchWithAuth('/api/' + path);
  if (response.ok) {
    const existing = await response.json();
    const entryId = id.slice(sharedRuleId.length + 1);
    const legacy = entryId && existing.description?.trim() === `Personer och notismottagare väljs i Nimly Access Manager (${entryId}).`;
    if (legacyOnly && existing.description === previousUnlockDescription) {
      await hass.callApi('POST', path, {...existing, description:rule.description});
      return;
    }
    if (legacyOnly && (!legacy || !isOriginalDoorRule(existing, entryId))) return;
    if (!legacy && ![rule.description, previousUnlockDescription].includes(existing.description)) {
      throw new Error('En annan automation använder redan samma ID.');
    }
    const fields = ['description', 'triggers', 'conditions', 'actions'];
    if (fields.every(field => JSON.stringify(existing[field]) === JSON.stringify(rule[field]))) return;
    const {trigger, condition, action, ...settings} = existing;
    await hass.callApi('POST', path, {...settings, alias:existing.alias || rule.alias,
      description:rule.description, triggers:rule.triggers, conditions:rule.conditions, actions:rule.actions});
    return;
  }
  if (response.status !== 404 || !create) throw new Error('Kunde inte läsa automationen i Home Assistant.');
  await hass.callApi('POST', path, rule);
}

class NimlyAccessPanel extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({mode:'open'});
    this.data = null;
    this.loading = false;
    this.dialog = null;
    this.error = '';
    this.notice = '';
    this.lastFetch = 0;
    this.fetching = false;
    this.expandedProfileId = null;
    this.diagnosticsOpen = false;
    this.historyOpen = false;
    this.openProfileSections = new Set();
    this.selectedEntryId = null;
    this.requestId = 0;
    this.legacyRuleChecks = new Map();
    this.historyPerson = '';
    this.historyCount = 10;
  }
  set hass(value) {
    const previous = this._hass;
    this._hass = value;
    if (!this.data && !this.fetching) this.refresh();
    else if (!this.dialog && this.doors.some(door => {
      const id = door.door_contact?.entity_id;
      return id && value.states[id]?.state !== previous?.states[id]?.state;
    })) this.render();
  }
  get doors() {
    return this.overview?.doors ?? (this.data && !this.data.discovery_only ? [this.data] : []);
  }
  get people() {
    return this.overview?.people ?? [];
  }
  set narrow(value) { this._narrow = value; }
  set panel(value) { this._panel = value; }
  connectedCallback() {
    this.render();
    this._interval = window.setInterval(() => { if (!this.dialog || ['doorGuide','devices'].includes(this.dialog.type)) this.refresh(); }, 12000);
  }
  disconnectedCallback() { window.clearInterval(this._interval); }
  async refresh(force = false) {
    if (!this._hass || (this.fetching && !force)) return;
    const requestId = ++this.requestId;
    this.fetching = true;
    try {
      const command = {type:'nimly_access_manager/status', overview:true};
      const result = await this._hass.callWS(command);
      if (requestId !== this.requestId) return;
      this.overview = result;
      const selected = result.doors.find(door => door.entry_id === this.selectedEntryId);
      if (this.selectedEntryId && !selected && this.dialog?.type !== 'devices') this.dialog = null;
      this.data = selected ?? result.doors[0] ?? result;
      this.selectedEntryId = this.data.discovery_only ? null : this.data.entry_id;
      this.error = '';
      const failures = [];
      for (const entity of unlockAutomationStates(this._hass)) {
        const id = entity.attributes.id;
        if (!this.legacyRuleChecks.has(id)) {
          this.legacyRuleChecks.set(id, updateUnlockAutomation(this._hass, id, {legacyOnly:true}));
        }
        try {
          await this.legacyRuleChecks.get(id);
        } catch {
          this.legacyRuleChecks.delete(id);
          failures.push(entity.attributes.friendly_name || entity.entity_id);
        }
        if (requestId !== this.requestId) return;
      }
      if (failures.length) this.error = 'Kunde inte uppdatera upplåsningsautomationerna i Home Assistant: ' + failures.join(', ');
    } catch (err) {
      if (requestId !== this.requestId) return;
      this.error = 'Kunde inte hämta data: ' + (err.message || 'okänt fel');
      if (err.code === 'not_found') {
        this.selectedEntryId = null;
        this.data = null;
        this.overview = null;
        this.dialog = null;
      }
    } finally {
      if (requestId === this.requestId) {
        this.fetching = false;
        this.render();
      }
    }
  }
  async addDevice(ieee, sourceEntryId) {
    if (this.loading) return;
    this.loading = true;
    this.error = '';
    this.notice = '';
    this.render();
    try {
      const {entry_id: addedEntryId} = await this._hass.callWS({type:'nimly_access_manager/device_add', entry_id:sourceEntryId, ieee_address:ieee});
      this.dialog = null;
      await this.refresh(true);
      const added = this.doors.find(door => door.entry_id === addedEntryId);
      this.notice = `${added?.lock_name || ieee} har lagts till. ${lastPinFilterHint}`;
    } catch (err) {
      this.error = err.message || 'Kunde inte lägga till låset.';
    } finally {
      this.loading = false;
      this.render();
    }
  }
  openEditor(id) {
    const profile = this.people.find(p => p.id === id);
    this.dialog = {type:'profile', id, profile};
    this.render();
  }
  openSchedule(id) {
    const profile = (this.data?.profiles || []).find((p) => p.id === id);
    if (!profile) return;
    this.dialog = {type:'schedule', profile};
    this.render();
  }
  credentialDoors(method, profileId, tagId) {
    if (tagId && this.doors.some(door => hasOlderTagSlot(door.profiles.find(p => p.id === profileId), tagId))) return [];
    return this.doors.filter(door => {
      if (method === 'pin') {
        return door.supports_pin && !door.profiles.some(p => p.id === profileId && p.managed);
      }
      if (tagId && door.profiles.find(p => p.id === profileId)?.rfid_tags?.some(
        grant => (grant.tag_id ?? grant.id) === tagId && grant.state !== 'revoked')) return false;
      return door.supported && (door.model === 'NimlyCodePRO' || (method !== 'fingerprintsensor' && door.model === 'NimlyCode'));
    });
  }
  selectCredentialDoor(entryId) {
    const {profile, method, tag} = this.dialog;
    const door = this.credentialDoors(method, profile.id, tag?.id).find(d => d.entry_id === entryId);
    if (!door || this.loading) return;
    this.data = door;
    this.selectedEntryId = door.entry_id;
    if (method === 'pin') return this.openPin(profile.id, 'add');
    if (method === 'rfid') {
      return this.run({type:'nimly_access_manager/enroll', method, profile_id:profile.id, tag_id:tag.id}, null,
        row => ({type:'doorGuide', profileId:profile.id, method, row}));
    }
    this.dialog = {type:'newPhysical', method, profileId:profile.id};
    this.render();
  }
  openPin(id, operation) {
    if (this.loading || this.data?.pin_blocked || this.data?.pin_status?.state === "awaiting_ack") { this.error = "Vänta tills PIN-operationen är klar eller manuellt verifierad."; this.render(); return; }
    const person = this.people.find(p => p.id === id);
    const profile = this.data.profiles.find(p => p.id === id) ||
      (operation === 'add' && person && {...person, slot:person.user_id});
    if (!profile) return;
    this.dialog = {type:'pin', profile, operation};
    this.render();
  }
  closeDialog() { this.dialog = null; this.render(); }
  async run(command, confirmationMessage, nextDialog) {
    if (this.loading) return;
    if (confirmationMessage && !window.confirm(confirmationMessage)) return;
    this.loading = true;
    this.error = '';
    this.render();
    try {
      const global = ['profile_save', 'person_remove', 'tag_create', 'tag_remove'].includes(command.type.split('/')[1]);
      const result = await this._hass.callWS(global ? command : {entry_id:this.data.entry_id, ...command});
      this.notice = command.type === 'nimly_access_manager/pin_submit'
        ? 'PIN-begäran skickades till låset.'
        : command.type === 'nimly_access_manager/profile_delete'
        ? (result.awaiting_ack ? 'Väntar på att låset kvitterar PIN-raderingen.' : 'Dörrens åtkomstuppgifter har tagits bort.')
        : 'Uppgifterna sparades.';
      if (command.type === 'nimly_access_manager/profile_save') {
        this.notice = `Användaren är sparad med ID ${padSlot(result.user_id)}.`;
        this.expandedProfileId = result.profile_id;
      }
      if (command.operation === 'occupied' && !result) {
        this.notice = 'Platsen är markerad som upptagen. Alla platser för metoden är nu upptagna.';
      }
      this.dialog = nextDialog && result ? nextDialog(result) : null;
      await this.refresh(true);
    } catch (err) {
      this.error = err.message || 'Åtgärden misslyckades';
    } finally {
      this.loading = false;
      this.render();
    }
  }
  bindEvents() {
    const root = this.shadowRoot;
    // Set the explicit door context before its button handler opens a dialog or sends a command.
    for (const section of root.querySelectorAll('[data-door-entry]')) {
      section.addEventListener('click', event => {
        if (!event.target.closest('button')) return;
        const door = this.doors.find(item => item.entry_id === section.dataset.doorEntry);
        if (!door || this.loading) { event.stopPropagation(); return; }
        this.selectedEntryId = door.entry_id;
        this.data = door;
      }, true);
    }
    root.querySelector('[data-devices]')?.addEventListener('click', () => {
      this.notice = '';
      this.dialog = {type:'devices'};
      this.render();
    });
    root.querySelectorAll('[data-add-device]').forEach(el => el.onclick = () => this.addDevice(el.dataset.addDevice, el.dataset.sourceEntry));
    root.querySelectorAll('a.door-main').forEach(link => link.onclick = event => {
      if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
      event.preventDefault();
      const {pathname, search, hash} = window.location;
      window.history.pushState({from:pathname + search + hash}, '', link.pathname);
      window.dispatchEvent(new CustomEvent('location-changed', {detail:{replace:false}}));
    });
    root.querySelectorAll('[data-edit-contact]').forEach(el => el.onclick = () => {
      const door = this.doors.find(item => item.entry_id === el.dataset.editContact);
      if (!door) return;
      const config = door.door_contact || {};
      this.dialog = {type:'doorContact', entryId:door.entry_id, name:door.lock_name,
        mqttDevice:door.mqtt_link_device_id || '',
        sensor:config.entity_id || '', target:config.target || '', minutes:config.delay_minutes ?? 5};
      this.render();
    });
    root.querySelector('#door-mqtt-device')?.addEventListener('change', event => { this.dialog.mqttDevice = event.target.value; });
    root.querySelector('#door-contact')?.addEventListener('change', event => {
      this.dialog.sensor = event.target.value;
      if (!this.dialog.sensor) this.dialog.target = '';
      this.render();
    });
    root.querySelector('#door-target')?.addEventListener('change', event => {
      this.dialog.target = event.target.value;
      this.render();
    });
    root.querySelector('#door-delay')?.addEventListener('input', event => { this.dialog.minutes = event.target.value; });
    root.querySelector('[data-contact-form]')?.addEventListener('submit', event => {
      event.preventDefault();
      const {entryId, mqttDevice, sensor, target, minutes} = this.dialog;
      this.run({type:'nimly_access_manager/door_contact', entry_id:entryId, entity_id:sensor,
        mqtt_link_device_id:mqttDevice, target, delay_minutes:target ? Number(minutes) : 5});
    });
    root.querySelector('[data-act="refresh"]')?.addEventListener('click', () => this.refresh());
    root.querySelector('[data-act="create"]')?.addEventListener('click', () => this.openEditor(null));
    root.querySelector('[data-history-person]')?.addEventListener('change', e => {
      this.historyPerson = e.target.value;
      this.historyCount = 10;
      this.render();
    });
    root.querySelector('[data-history-more]')?.addEventListener('click', () => {
      this.historyCount += 20;
      this.render();
    });
    root.querySelectorAll('[data-notifications]').forEach(el => el.onclick = () => {
      const profile = this.people.find(p => p.id === el.dataset.notifications);
      if (!profile) return;
      this.dialog = {type:'notifications', profile, target:profile.legacy_unlock_notify_targets ? null : profile.unlock_notify_target || ''};
      this.render();
    });
    root.querySelector('#notify-target')?.addEventListener('change', e => {
      this.dialog.target = e.target.value;
      this.render();
    });
    root.querySelector('[data-save-notifications]')?.addEventListener('click', () => this.saveNotifications());
    root.querySelectorAll('[data-profile-toggle]').forEach(el => el.addEventListener('click', () => this.toggleProfile(el.dataset.profileToggle)));
    root.querySelectorAll('[data-edit]').forEach(el => el.addEventListener('click', () => this.openEditor(el.dataset.edit)));
    root.querySelectorAll('[data-schedule]').forEach(el => el.addEventListener('click', () => this.openSchedule(el.dataset.schedule)));
    root.querySelector('[data-act="saveschedule"]')?.addEventListener('click', () => this.saveSchedule());
    root.querySelectorAll('[data-datetime-part]').forEach(el=>el.addEventListener('change',()=>{
      if (!el.value) return; // Clearing a field is intentional; only fill on an actual selection.
      completeDateTimeParts(root,el.dataset.datetimePart);
    }));
    root.querySelectorAll('[data-use-now]').forEach(el=>el.addEventListener('click',()=>{
      const now=stockholmNowParts();
      for(const part of ['date','hour','minute']) root.querySelector(`#${el.dataset.useNow}-${part}`).value=now[part];
    }));
    root.querySelectorAll('[data-external-access]').forEach(el=>el.addEventListener('click',()=>this.setExternalAccess(el.dataset.profileId, el.dataset.externalAccess, el.dataset.hasAccess === 'true')));
    root.querySelectorAll('[data-grant]').forEach(el => el.onclick = () => {
      const profile = this.people.find(p => p.id === el.dataset.profile);
      this.dialog = {type:'chooseDoor', profile, method:el.dataset.grant};
      this.render();
    });
    root.querySelector('[data-new-tag]')?.addEventListener('click', el => {
      const profile = this.people.find(p => p.id === el.currentTarget.dataset.newTag);
      const id = Array.from(crypto.getRandomValues(new Uint8Array(16)), byte => byte.toString(16).padStart(2, '0')).join('');
      this.dialog = {type:'newTag', profile, id, label:''};
      this.render();
    });
    root.querySelector('#tag-label')?.addEventListener('input', e => { this.dialog.label = e.target.value; });
    root.querySelector('[data-save-tag]')?.addEventListener('click', () => this.saveTag());
    root.querySelectorAll('[data-tag-door]').forEach(el => el.onclick = () => {
      const profile = this.people.find(p => p.id === el.dataset.profile);
      const tag = profile.tags.find(t => t.id === el.dataset.tagDoor);
      this.dialog = {type:'chooseDoor', profile, method:'rfid', tag};
      this.render();
    });
    root.querySelectorAll('[data-remove-tag]').forEach(el => el.onclick = () => {
      const profile = this.people.find(p => p.id === el.dataset.profile);
      const tag = profile.tags.find(t => t.id === el.dataset.removeTag);
      this.run({type:'nimly_access_manager/tag_remove', profile_id:profile.id, tag_id:tag.id},
        `Ta bort brickan ${tag.label} från ${profile.name}?`);
    });
    root.querySelectorAll('[data-credential-door]').forEach(el => el.onclick = () => this.selectCredentialDoor(el.dataset.credentialDoor));
    root.querySelector('[data-remove-person]')?.addEventListener('click', () => {
      const profile = this.dialog.profile;
      this.run({type:'nimly_access_manager/person_remove', profile_id:profile.id, confirm:true},
        `Ta bort ${profile.name} från användarregistret och frigör ID ${padSlot(profile.user_id)}?${profile.tags?.length ? ' Personens brickor tas också bort ur appen.' : ''}`);
    });
    root.querySelector('[data-reserve]')?.addEventListener('click', () => {
      const {method, profileId} = this.dialog;
      const label = root.querySelector('#physical-label').value.trim() || methodLabel(method);
      this.run({type:'nimly_access_manager/enroll', profile_id:profileId, method, label}, null,
        row => ({type:'doorGuide', profileId, method, row}));
    });
    root.querySelectorAll('[data-guide]').forEach(el => el.onclick = () => {
      const profile = this.data.profiles.find(p => p.id === el.dataset.profile);
      const row = physicalRows(profile).find(r => r.id === el.dataset.guide);
      if (row) { this.dialog = {type:'doorGuide', profileId:profile.id, method:row.method, row}; this.render(); }
    });
    root.querySelectorAll('[data-enrollment-change]').forEach(el => el.onclick = () => {
      const {method, profileId, row} = this.dialog;
      const operation = el.dataset.enrollmentChange;
      const command = {type:'nimly_access_manager/enrollment_change', method, credential_id:row.id, operation};
      let confirmation;
      if (operation === 'release') {
        command.confirm_slot_empty = true;
        confirmation = `Frigör plats ${padSlot(row.slot)} för ${methodLabel(method).toLowerCase()} på ${this.data.lock_name}? Bekräfta att den aldrig registrerades eller har raderats och kontrollerats vid dörren.`;
      } else if (operation === 'occupied') {
        confirmation = method === 'rfid' ? `Pausa registreringen på ${this.data.lock_name}? Brickan behåller plats ${padSlot(row.slot)}.`
          : 'Markera platsen som upptagen sedan tidigare och tilldela en annan plats?';
      } else if (operation === 'resume') {
        command.confirm_slot_empty = true;
        confirmation = `Har du kontrollerat vid ${this.data.lock_name} att RFID-plats ${padSlot(row.slot)} är tom?`;
      }
      this.run(command, confirmation, ['release', 'cancel'].includes(operation) ? null :
        next => ({type:'doorGuide', profileId, method, row:next}));
    });
    root.querySelectorAll('[data-rfid-revoke]').forEach(el=>el.addEventListener('click',()=>this.revokeRfid(el.dataset.rfidRevoke)));
    root.querySelectorAll('[data-rfid-resolve]').forEach(el=>el.addEventListener('click',()=>this.resolveRfid(el.dataset.rfidResolve==='yes')));
    root.querySelectorAll('[data-pin]').forEach(el => el.addEventListener('click', () => this.openPin(el.dataset.pin, el.dataset.op)));
    root.querySelectorAll('[data-mark-empty]').forEach(el => el.addEventListener('click', () => this.markEmpty(el.dataset.markEmpty)));
    root.querySelector('[data-act="cancel"]')?.addEventListener('click', () => this.closeDialog());
    root.querySelector('[data-act="save"]')?.addEventListener('click', () => this.saveProfile());
    root.querySelectorAll('[data-remove-access]').forEach(el => el.onclick = () => this.deleteProfile(el.dataset.removeAccess));
    root.querySelectorAll('[data-act="cancel-delete"]').forEach(el => el.addEventListener('click', () => this.run({type:'nimly_access_manager/profile_delete_cancel',confirm:true}, 'Avbryt endast borttagningsbegäran? Profilen behålls. Detta återkallar INTE någon kod. Fortsätt endast om PIN-operationen är avslutad och verifierad.')));
    root.querySelector('[data-act="submitpin"]')?.addEventListener('click', () => this.submitPin());
    root.querySelectorAll('[data-expiry-arm]').forEach(el => el.addEventListener('click', () => this.armExpiry(el.dataset.expiryArm)));
    root.querySelectorAll('[data-act="expiry-clear"]').forEach(el => el.addEventListener('click', () => this.clearExpiry()));
    root.querySelectorAll('[data-act="refresh-diagnostics"]').forEach(el => el.addEventListener('click', () => this.refresh()));
    root.querySelectorAll('[data-expiry-reconcile]').forEach(el => el.addEventListener('click', () => this.resolveExpiry(el.dataset.expiryReconcile === 'yes')));
    root.querySelectorAll('[data-verify]').forEach(el => el.addEventListener('click', () => this.resolvePin(el.dataset.verify === "yes")));
  }
  setExternalAccess(profileId, lockId, hasAccess) {
    const p = (this.data?.profiles || []).find(profile => profile.id === profileId);
    const lock = (this.data?.locks || []).find(item => item.id === lockId);
    if (!p || !lock || lock.management !== 'external') return;
    const verb = hasAccess ? 'markera att personen har' : 'ta bort den lokala markeringen för';
    this.run({type:'nimly_access_manager/external_access_set', profile_id:p.id, lock_id:lock.id, has_access:hasAccess, confirm_external:true},
      `${verb} access till ${lock.name}? Detta är endast en lokal anteckning i Nimly Access Manager. Inget kommando skickas till ${lock.name} eller Nimly Connect.`);
  }
  toggleProfile(id) {
    if (!id) return;
    this.expandedProfileId = this.expandedProfileId === id ? null : id;
    this.render();
  }
  saveTag() {
    const {profile, id, label} = this.dialog;
    if (!label.trim()) { this.error = 'Ange ett namn på brickan.'; this.render(); return; }
    return this.run({type:'nimly_access_manager/tag_create', profile_id:profile.id, tag_id:id, label:label.trim()}, null,
      tag => this.credentialDoors('rfid', profile.id, tag.id).length ? {type:'chooseDoor', profile, method:'rfid', tag} : null);
  }
  revokeRfid(id) {
    const tag=(this.data?.profiles||[]).flatMap(p=>p.rfid_tags||[]).find(t=>t.id===id);
    if(!tag)return;
    this.run({type:'nimly_access_manager/rfid_revoke',credential_id:id,confirm_slot_owner:true},
      `RADERA RFID-bricka ${tag.label}, plats ${tag.slot}, på ${this.data.lock_name}? Kontrollera noggrant att detta är brickans faktiska plats. Dörren ska vara öppen. Kommandot skickas EN gång; därefter krävs fysisk verifiering innan annan kodhantering.`);
  }
  resolveRfid(success) {
    const op=this.data?.rfid_operation;
    if(!op)return;
    this.run({type:'nimly_access_manager/rfid_resolve',success,confirm_physical_test:true},
      `Har du väntat minst två minuter och FYSISKT TESTAT RFID-brickan på plats ${op.slot} med ÖPPEN dörr? Bekräftar du att brickan ${success?'INTE längre fungerar':'FORTFARANDE fungerar'}? Inget nytt kommando skickas.`);
  }
  saveSchedule() {
    const p = this.dialog?.profile;
    if (!p) return;
    const root = this.shadowRoot;
    const mode = root.querySelector('#sched-mode')?.value || 'permanent';
    let schedule = {mode};
    if (mode === 'range') {
      try {
        schedule.start = readDateTimeParts(root,'sched-start');
        schedule.end = readDateTimeParts(root,'sched-end');
      } catch (err) {
        this.error = err.message;
        // Do not re-render: that would wipe the partially edited form.
        const message = root.querySelector('[data-schedule-error]');
        if (message) message.textContent = this.error;
        return;
      }
      if (!schedule.end) {
        this.error = 'Välj ett slutdatum eller en sluttid.';
        const message = root.querySelector('[data-schedule-error]');
        if (message) message.textContent = this.error;
        return;
      }
    }
    if (mode === 'weekly') {
      schedule.days = [...root.querySelectorAll('[data-weekday]:checked')].map(x => Number(x.value));
      schedule.start_time = root.querySelector('#sched-start-time')?.value || '';
      schedule.end_time = root.querySelector('#sched-end-time')?.value || '';
    }
    this.run({type:'nimly_access_manager/schedule_save',profile_id:p.id,schedule});
  }
  saveProfile() {
    const root = this.shadowRoot;
    const name = root.querySelector('#profile-name')?.value.trim();
    const category = root.querySelector('#profile-category')?.value;
    const person_entity_id = root.querySelector('#profile-person')?.value || '';
    if (!name) {
      this.error = 'Ange profilens namn.'; this.render(); return;
    }
    const command = {type:'nimly_access_manager/profile_save',name,category,person_entity_id};
    if (this.dialog?.id) command.profile_id = this.dialog.id;
    this.run(command);
  }
  markEmpty(id) {
    const p = (this.data?.profiles || []).find(profile => profile.id === id);
    if (!p) return;
    this.run({type:'nimly_access_manager/profile_mark_empty',profile_id:p.id,confirm_physical_check:true},
      `Markera PIN-plats ${p.slot} för ${p.name} som tom enligt din egen kontroll? `+
      'Detta skickar INGET till låset, verifierar INTE alla tidigare koder och återkallar INGEN tagg. '+
      'Fortsätt bara om du själv är säker på att PIN-platsen inte används.');
  }
  deleteProfile(id) {
    const p = this.data.profiles.find(profile => profile.id === id);
    if (!p) return;
    this.run({type:'nimly_access_manager/profile_delete',profile_id:p.id,confirm:true,confirm_slot_owner:true},
      p.pin_assigned === false || ['cleared_ack','marked_empty'].includes(p.pin_inventory_state)
        ? `Ta bort åtkomstkopplingen mellan ${p.name} och ${this.data.lock_name}? Användar-ID:t förblir reserverat.`
        : `Ta bort åtkomsten för ${p.name} på ${this.data.lock_name}? Kontrollera att PIN-plats ${p.slot} tillhör personen. Låset får ett kommando att radera koden på den platsen.`);
  }
  submitPin() {
    const {profile, operation} = this.dialog || {};
    if (!profile) return;
    const el = this.shadowRoot.querySelector('#pin-input');
    const pin = operation === 'add' ? (el?.value || '') : undefined;
    if (el) el.value = ''; // Clear DOM reference before any asynchronous operation.
    const command = {type:'nimly_access_manager/pin_submit',profile_id:profile.id,operation,confirm:true};
    if (operation === 'delete' && !profile.managed) command.confirm_legacy_slot = true;
    if (operation === 'add') command.pin = pin;
    const message = operation === 'add'
      ? `Programmera PIN för ${profile.name} på ${this.data.lock_name}, plats ${profile.slot}? KONTROLLERA att den fysiska platsen är ledig: integrationen kan inte läsa alla befintliga PIN-platser. Kommandot kan skriva över en existerande kod. Håll dörren öppen.`
      : `Återkalla PIN för ${profile.name} på ${this.data.lock_name}, plats ${profile.slot}? ${profile.managed?'':'Äldre kod: systemet kan inte verifiera ägarskapet. KONTROLLERA att platsen tillhör denna profil innan du fortsätter. '}Detta kan ta bort personens tillträde.`;
    this.run(command, message);
    // The password exists only in the transient command and never in persistent state.
  }
  resolvePin(success) {
    const pin = this.data?.pin_status || {};
    const action = pin.kind === 'delete' ? 'radering' : 'programmering';
    const check = success ? 'verifierat att operationen genomfördes' : 'verifierat att operationen INTE genomfördes';
    this.run({type:'nimly_access_manager/pin_resolve',success,confirm:true},
      `Bekräfta först fysisk kontroll med öppen dörr. Har du ${check} för ${action} på plats ${pin.slot}? ` +
      'Resultatet sparas för den här dörren.');
  }
  armExpiry(id) {
    const p = (this.data?.profiles||[]).find(x => x.id === id);
    if (!p) return;
    this.run({type:'nimly_access_manager/expiry_arm',profile_id:p.id,confirm:true},
      `Aktivera EN automatisk radering för ${p.name} (plats ${p.slot}) vid ${p.schedule?.end}? PIN-koden måste redan vara programmerad och testad. Systemet aktiverar ingen kod vid start. Om Home Assistant eller Zigbee ligger nere kan PIN-koden fortsätta fungera efter sluttiden.`);
  }
  clearExpiry() {
    this.run({type:'nimly_access_manager/expiry_cancel',confirm:true},
      'Avsluta den här tidsstyrningen? För en aktiv tidsstyrning AVBRYTS då framtida automatisk återkallelse. Gör endast detta om det är avsikten.');
  }
  resolveExpiry(success) {
    this.run({type:'nimly_access_manager/expiry_reconcile',success,confirm:true},
      `Har du med ÖPPEN dörr fysiskt verifierat att den utgångna koden ${success?'inte längre fungerar':'fortfarande fungerar'}? Vänta minst två minuter efter raderingsförsöket. Detta skickar inget nytt kommando.`);
  }
  notificationRules(profileId) {
    const rules = unlockAutomationStates(this._hass);
    const doors = this.doors.filter(door => door.profiles?.some(p => p.id === profileId));
    if (!doors.length || !rules.length) return rules.slice(0, 1);
    // Match the routing condition in the automation, including disabled door rules.
    const routed = doors.map(door => {
      const doorRuleId = sharedRuleId + '_' + door.entry_id;
      return rules.find(rule => rule.attributes.id === doorRuleId) ?? rules[0];
    });
    return [...new Set(routed)];
  }
  async saveNotifications() {
    if (this.loading || this.dialog.target === null) return;
    const {profile, target} = this.dialog;
    this.loading = true;
    this.error = '';
    this.notice = '';
    this.render();
    try {
      if (target) {
        const rules = this.notificationRules(profile.id);
        if (!rules.length) await updateUnlockAutomation(this._hass, sharedRuleId, {create:true});
        for (const rule of rules) {
          const id = rule.attributes.id;
          await this.legacyRuleChecks.get(id);
          await updateUnlockAutomation(this._hass, id);
        }
      }
      await this._hass.callWS({type:'nimly_access_manager/unlock_notifications', profile_id:profile.id, target});
      this.notice = target ? `Notismottagare för ${profile.name} sparad.` : `Upplåsningsnotiser för ${profile.name} avstängda.`;
      this.dialog = null;
      await this.refresh(true);
    } catch (err) {
      this.error = 'Kunde inte spara upplåsningsnotisen. ' + (err.message || 'Kontrollera att Home Assistants automationsredigerare är tillgänglig.');
    } finally {
      this.loading = false;
      this.render();
    }
  }
  renderHistory() {
    const history = this.doors.some(door => Array.isArray(door.unlock_history))
      ? this.doors.flatMap(door => (door.unlock_history || []).map(row => ({...row, door:door.lock_name})))
          .sort((a, b) => Date.parse(b.at) - Date.parse(a.at)).slice(0, this.data.history_limit)
      : null;
    const heading = `<details class="diagnostics history" data-history ${this.historyOpen ? 'open' : ''}><summary>Händelselogg</summary>`;
    if (!history) return heading + '<div class="diagnostic-body">Väntar på Nimly-integrationen.</div></details>';
    const names = new Map(this.people.map(p => [p.id, p.name]));
    for (const row of history) {
      const id = row.profile_id ?? row.pin_reference?.id;
      const name = row.profile_name ?? row.pin_reference?.name;
      if (id && name && !names.has(id)) names.set(id, name);
    }
    if (this.historyPerson !== 'unknown' && !names.has(this.historyPerson)) this.historyPerson = '';
    const selected = this.historyPerson;
    const matches = history.filter(row => !selected || (selected === 'unknown'
      ? !row.profile_id : (row.profile_id ?? row.pin_reference?.id) === selected));
    const userCell = row => {
      if (row.profile_name) return escapeHtml(row.profile_name);
      if (row.pin_reference) {
        const basis = row.pin_reference.source === 'door' ? 'Tilldelad PIN-plats · ej kvitterad'
          : 'Matchar appens användar-ID · PIN-koppling saknas på dörren';
        return `${escapeHtml(row.pin_reference.name)}<br><small>${basis}</small>`;
      }
      if (row.current_pin_reference) {
        const basis = row.current_pin_reference.source === 'door' ? 'PIN-platsen tillhör i dag' : 'Appens användar-ID tillhör i dag';
        return `Okänd vid upplåsningen<br><small>${basis} ${escapeHtml(row.current_pin_reference.name)}</small>`;
      }
      return 'Okänd användare';
    };
    const timeZone = this._hass.config.time_zone;
    const format = new Intl.DateTimeFormat('sv-SE', {timeZone, dateStyle:'short', timeStyle:'medium'});
    const option = (id, name) => `<option value="${escapeHtml(id)}" ${selected === id ? 'selected' : ''}>${escapeHtml(name)}</option>`;
    return `${heading}<div class="diagnostic-body"><div class="people-shell-head">
      <label>Användare <select data-history-person>${option('', 'Alla')}${[...names].sort((a,b) => a[1].localeCompare(b[1],'sv')).map(([id,name]) => option(id,name)).join('')}${option('unknown','Okänd eller obekräftad')}</select></label></div>
      <p class="muted">De senaste ${escapeHtml(this.data.history_limit)} upplåsningarna på dina dörrar. Tid i ${escapeHtml(timeZone)}.</p>
      ${matches.length ? `<div class="diag-table-wrap"><table><thead><tr><th>Tid</th><th>Användare</th><th>Dörr</th><th>Metod</th><th>Plats</th></tr></thead>
      <tbody>${matches.slice(0, this.historyCount).map(row => `<tr><td><time datetime="${escapeHtml(row.at)}">${escapeHtml(format.format(new Date(row.at)))}</time></td><td>${userCell(row)}</td><td>${escapeHtml(row.door)}</td><td>${escapeHtml(unlockMethods[row.method] || 'Okänd')}</td><td>${escapeHtml(row.user_slot ?? '–')}</td></tr>`).join('')}</tbody></table></div>` : '<p>Inga registrerade upplåsningar för det här urvalet.</p>'}
      ${matches.length > this.historyCount ? '<button data-history-more>Visa fler upplåsningar</button>' : ''}</div></details>`;
  }
  renderDoorOverview() {
    if (!this.doors.length) return '';
    const tiles = this.doors.map(door => {
      const id = door.door_contact?.entity_id;
      const state = id && this._hass?.states?.[id]?.state;
      const position = state === 'on' ? 'Öppen' : state === 'off' ? 'Stängd' : id ? 'Dörrläge okänt' : 'Ingen dörrsensor';
      const icon = state === 'on' ? 'mdi:door-open' : state === 'off' ? 'mdi:door-closed' : 'mdi:door';
      const lock = door.inventory_received && door.present === false ? null : door.lock_state?.toLowerCase();
      const locked = lock === 'locked' || lock === 'lock';
      const warning = doorLockWarnings[lock];
      const status = `${position} · ${locked ? 'Låst' : warning || 'Låsstatus okänd'}`;
      const tone = state === 'on' || warning ? 'alert' : state === 'off' && locked ? 'secure' : 'unknown';
      const name = escapeHtml(door.lock_name);
      const reading = `<span class="door-symbol" aria-hidden="true"><ha-icon icon="${icon}"></ha-icon></span>
        <strong>${name}</strong><span class="door-status">${status}</span>`;
      const device = door.mqtt_device_id
        ? `<a class="door-main" href="/config/devices/device/${encodeURIComponent(door.mqtt_device_id)}"
             aria-label="${name}, ${status}. Öppna MQTT-enheten">${reading}</a>`
        : `<div class="door-main">${reading}<span class="door-status">Enhetslänk saknas</span></div>`;
      const settings = `Sensor- och notisinställningar för ${name}`;
      return `<div class="door-tile door-${tone}">${device}
        <button type="button" class="door-settings" data-edit-contact="${escapeHtml(door.entry_id)}"
          aria-label="${settings}" title="${settings}">
          <ha-icon icon="mdi:cog-outline" aria-hidden="true"></ha-icon>
        </button>
      </div>`;
    }).join('');
    return `<section class="door-overview"><h2>Dörrar</h2><div class="door-grid">${tiles}</div></section>`;
  }
  renderDialog() {
    const d = this.dialog;
    if (!d) return '';
    if (d.type === 'doorContact') {
      const types = [undefined, null, 'door', 'garage_door', 'opening', 'window'];
      const sensors = Object.values(this._hass.states).filter(s => s.entity_id.startsWith('binary_sensor.')
        && types.includes(s.attributes.device_class)).sort((a,b) =>
        (a.attributes.friendly_name || a.entity_id).localeCompare(b.attributes.friendly_name || b.entity_id, 'sv'));
      return `<form class="modal" data-contact-form><h2>Dörrinställningar för ${escapeHtml(d.name)}</h2>
        <label>MQTT-lås för dörrlänken<select id="door-mqtt-device" ${this.loading?'disabled':''}>${mqttLockOptions(this._hass, d.mqttDevice)}</select></label>
        <label>Magnetkontakt<select id="door-contact" ${this.loading?'disabled':''}><option value="">Ingen dörrsensor</option>
        ${sensors.map(s => `<option value="${escapeHtml(s.entity_id)}" ${s.entity_id === d.sensor?'selected':''}>${escapeHtml(s.attributes.friendly_name || s.entity_id)}${s.attributes.friendly_name ? ' · ' + escapeHtml(s.entity_id) : ''}</option>`).join('')}
        ${d.sensor && !sensors.some(s => s.entity_id === d.sensor) ? `<option value="${escapeHtml(d.sensor)}" selected>${escapeHtml(d.sensor)} (otillgänglig)</option>` : ''}</select></label>
        ${d.sensor ? `<label>Påminnelse vid öppen dörr<select id="door-target" ${this.loading?'disabled':''}>${notificationOptions(this._hass, d.target)}</select></label>` : ''}
        ${d.sensor && d.target ? `<label>Påminn efter (minuter)<input id="door-delay" type="number" min="1" max="1440" step="1" required value="${escapeHtml(d.minutes)}" ${this.loading?'disabled':''}></label>` : ''}
        <div class="actions"><button type="button" data-act="cancel" ${this.loading?'disabled':''}>Avbryt</button><button type="submit" class="primary" ${this.loading?'disabled':''}>Spara</button></div></form>`;
    }
    if (d.type === 'newTag') {
      return `<section class="modal"><h2>Lägg till bricka för ${escapeHtml(d.profile.name)}</h2>
        <p>RFID-plats ${escapeHtml(padSlot(d.profile.user_id))} på varje dörr.</p>
        <label>Namn på brickan<input id="tag-label" maxlength="60" value="${escapeHtml(d.label)}" placeholder="Till exempel grön nyckelbricka" autocomplete="off"></label>
        <div class="actions"><button data-act="cancel">Avbryt</button><button class="primary" data-save-tag>Spara bricka</button></div></section>`;
    }
    if (d.type === 'chooseDoor') {
      const methods = {pin:'PIN-kod', fingerprintsensor:'fingeravtryck'};
      return `<section class="modal"><h2>Välj dörr för ${escapeHtml(d.tag?.label ?? methods[d.method])}</h2>
        <p>${escapeHtml(d.profile.name)} · Användar-ID ${escapeHtml(padSlot(d.profile.user_id))}</p>
        ${d.tag ? `<p>Registrera brickan på RFID-plats ${escapeHtml(padSlot(d.profile.user_id))} vid den dörr du väljer.</p>` : ''}
        <div class="actions">${this.credentialDoors(d.method, d.profile.id, d.tag?.id).map(door =>
          `<button data-credential-door="${escapeHtml(door.entry_id)}">${escapeHtml(door.lock_name)}</button>`).join('')}</div>
        <div class="actions"><button data-act="cancel">${d.tag ? 'Till användaren' : 'Avbryt'}</button></div></section>`;
    }
    if (d.type === 'devices') {
      const devices = (this.overview ?? this.data)?.available_devices || [];
      return `<section class="modal"><h2>Lägg till lås</h2>
        <p class="alert">${lastPinFilterHint}</p>
        ${devices.length ? devices.map(device => `<div class="credential-row"><div><strong>${escapeHtml(device.friendly_name)}</strong><br>
          <small>${escapeHtml(device.model_id)} · ${escapeHtml(device.ieee_address)}</small></div>
          <button data-add-device="${escapeHtml(device.ieee_address)}" data-source-entry="${escapeHtml(device.source_entry_id)}" ${this.loading?'disabled':''}>Lägg till</button></div>`).join('')
          : `<p>${(this.overview ?? this.data)?.inventory_received ? 'Inga fler Nimly-lås hittades i Zigbee2MQTT.' : 'Väntar på enhetslistan från Zigbee2MQTT.'}</p>`}
        <div class="actions"><button data-act="cancel" ${this.loading?'disabled':''}>Stäng</button></div></section>`;
    }
    if (d.type === 'notifications') {
      const inactiveRules = this.notificationRules(d.profile.id).filter(rule => rule.state !== 'on');
      return `<section class="modal"><h2>Notis vid upplåsning</h2><p>Välj vem som får en notis när ${escapeHtml(d.profile.name)} låser upp. Valet gäller alla dörrar som personen har eller får åtkomst till.</p>
        ${d.profile.legacy_unlock_notify_targets ? '<p>Olika mottagare har valts för dörrarna. Dina tidigare val gäller tills du sparar ett gemensamt val.</p>' : ''}
        <label>Mottagare<select id="notify-target" ${this.loading?'disabled':''}>
        ${d.target === null ? '<option value="" selected disabled>Välj en gemensam inställning</option>' : ''}
        ${notificationOptions(this._hass, d.target)}</select></label>
        <p class="fine">Appen skapar och uppdaterar den gemensamma automationen ”Nimly Access – notis vid upplåsning”.</p>
        ${inactiveRules.map(rule => `<p>Avstängd eller otillgänglig automation · <a href="/config/automation/edit/${encodeURIComponent(rule.attributes.id)}">${escapeHtml(rule.attributes.friendly_name || rule.entity_id)}</a></p>`).join('')}
        <div class="actions"><button data-act="cancel" ${this.loading?'disabled':''}>Avbryt</button><button class="primary" data-save-notifications ${this.loading || d.target === null?'disabled':''}>Spara</button></div></section>`;
    }
    if (d.type === 'newPhysical') {
      const kind = methodLabel(d.method);
      return `<section class="modal"><h2>Lägg till ${kind.toLowerCase()}</h2>
        <label>Namn<input id="physical-label" maxlength="60" placeholder="${kind}" autocomplete="off"></label>
        <p>När du skapar accessen reserverar appen en plats på ${escapeHtml(this.data.lock_name)} och visar stegen vid dörren.</p>
        <div class="actions"><button data-act="cancel">Stäng</button><button class="primary" data-reserve>Skapa access</button></div></section>`;
    }
    if (d.type === 'doorGuide') {
      const profile = this.data?.profiles.find(p => p.id === d.profileId);
      const latest = profile && physicalRows(profile).find(r => r.id === d.row.id);
      if (!latest) return '<section class="modal"><p>Den här reservationen finns inte i det aktuella registret.</p><button data-act="cancel">Till användaren</button></section>';
      const row = latest;
      const slot = escapeHtml(padSlot(row.slot));
      const isTag = d.method === 'rfid';
      const codeModel = this.data.model === 'NimlyCode';
      let body;
      if (isTag && row.slot !== profile.user_id) {
        const newSlot = escapeHtml(padSlot(profile.user_id));
        body = `<p>Appen har sparat plats ${slot} för den här dörren. Vid ny registrering används plats ${newSlot}, som är personens användar-ID.</p>`;
        if (row.state === 'slot_occupied') {
          body += `<p>Plats ${slot} är markerad som upptagen. Avbryt den gamla reservationen i appen och lägg sedan till dörren igen för att registrera brickan på plats ${newSlot}.</p>
            <button data-enrollment-change="cancel">Avbryt reservationen</button>`;
        } else {
          if (row.state === 'linked_unverified') body += `<p>Kopplingen saknar en bekräftad provupplåsning. Prova brickan i ${escapeHtml(this.data.lock_name)}. Om den låser upp kan du se vilken plats låset rapporterar i händelseloggen.</p>`;
          body += `<p>För att byta plats, kontrollera först vad som finns på plats ${slot} vid dörren. Om den här brickan finns där, ta bort den på låset och kontrollera att den avvisas.</p>
            <p>När du vet att plats ${slot} är tom, välj ”Frigör tom plats”. Välj sedan ”Lägg till dörr” på brickan och följ guiden för plats ${newSlot}.</p>`;
        }
      } else if (row.state === 'slot_occupied') {
        body = `<p>RFID-plats ${slot} är upptagen på ${escapeHtml(this.data.lock_name)}. Registreringen kan fortsätta när du har kontrollerat att platsen är tom vid dörren.</p>
          <div class="actions"><button data-enrollment-change="cancel">Avbryt registreringen</button>
          <button data-enrollment-change="resume">Platsen är nu tom</button></div>`;
      } else if (row.state === 'reserved') {
        body = `<ol><li>Gå till knappsatsen på utsidan av ${escapeHtml(this.data.lock_name)}.</li>
          <li>${codeModel ? `Öppna registrering av nyckelbricka enligt manualen för din Nimly Code och ange användarplats <b>${slot}</b>.` : `Tryck <b>${isTag ? '#03' : '#04'}</b>, sedan <b>${slot}</b>, din masterkod och <b>#</b>.`}</li>
          <li>${isTag ? 'Håll brickan mot Nimly-symbolen.' : 'Lägg fingret på den tända läsaren. Lyft vid varje pip och lägg tillbaka fingret i lite olika vinklar tills du får grönt ljus och en lång signal.'}</li></ol>
          <p>Om du känner igen platsen från en äldre registrering, markera den som upptagen innan du knappar in numret.</p>
          <div class="actions"><button data-enrollment-change="occupied">Platsen används redan</button>
          <button class="primary" data-enrollment-change="ready">Jag är klar – prova upplåsning</button></div>`;
      } else if (row.state === 'awaiting_unlock') {
        const expired = Date.now() >= row.verify_until * 1000;
        body = expired ? '<p>Ingen matchande provupplåsning bekräftades i tid. Platsen är fortfarande reserverad.</p><button data-enrollment-change="ready">Starta nytt prov</button>'
          : `<p>Provlås upp ${escapeHtml(this.data.lock_name)} med ${isTag ? 'den nya brickan' : 'det registrerade fingret'} inom två minuter. Guiden uppdateras när låset rapporterar plats ${slot}.</p>`;
      } else {
        body = row.state === 'verified' ? '<p>Provupplåsningen är verifierad.</p>' : '<p>Kopplingen är sparad i appen. En bekräftad provupplåsning saknas.</p>';
        if (isTag) body += `<p>För att ta bort åtkomsten, radera brickan på plats ${slot} vid ${escapeHtml(this.data.lock_name)}. Kontrollera att brickan avvisas innan du frigör platsen i appen.</p>`;
        if (!isTag) body += `<p>Vid borttagning, använd <b>#04 ${slot} [masterkod] *0</b> på knappsatsen. Kontrollera att fingret inte längre låser upp innan du frigör platsen.</p>`;
      }
      return `<section class="modal"><h2>${escapeHtml(row.label)} · plats ${slot}</h2>
        <p>${escapeHtml(profile?.name)} · ${escapeHtml(this.data.lock_name)} · ${methodLabel(d.method)}</p>${body}
        <p><a href="${codeModel ? 'https://nimly.se/product/code-swe/' : `https://nimly.se/wp-content/uploads/2026/01/SE-Code-Pro-Product-Guide-120126.pdf#page=${isTag ? 16 : 17}`}" target="_blank" rel="noopener noreferrer">Nimlys guide för ${codeModel ? 'Code' : 'Code Pro'}</a></p>
        <div class="actions"><button data-act="cancel">Stäng</button>
        ${row.state === 'slot_occupied' ? '' : '<button data-enrollment-change="release">Frigör tom plats</button>'}
        ${isTag && !codeModel && !pendingCredential(row) ? `<button class="danger" data-rfid-revoke="${escapeHtml(row.id)}" ${this.data.rfid_operation || this.data.pin_blocked || this.data.expiry_job || this.data.pin_status?.state === 'awaiting_ack' ? 'disabled' : ''}>Skicka radering till låset</button>` : ''}</div></section>`;
    }
    if (d.type === 'profile') {
      const p = d.profile || {};
      const categories = [['family','Familj'],['guest','Gäst'],['service','Hantverkare']];
      const persons = Object.values(this._hass?.states || {}).filter(s => s.entity_id.startsWith('person.'));
      const options = `<option value="">Ingen koppling</option>` + persons.map((s) =>
        `<option value="${escapeHtml(s.entity_id)}" ${s.entity_id===p.person_entity_id?'selected':''}>${escapeHtml(s.attributes.friendly_name || s.entity_id)}</option>`).join('');
      return `<section class="modal"><h2>${d.id?'Redigera användare':'Ny användare'}</h2>
        <label>Namn<input id="profile-name" maxlength="60" value="${escapeHtml(p.name || '')}" autocomplete="off"></label>
        <label>Kategori<select id="profile-category">${categories.map(([value,text])=>`<option value="${value}" ${(p.category===value || (value==='family' && p.category==='other'))?'selected':''}>${text}</option>`).join('')}</select></label>
        <label>Home Assistant-person<select id="profile-person">${options}</select></label>
        <p>${d.id ? `Användar-ID ${escapeHtml(padSlot(p.user_id))}` : 'Ett användar-ID reserveras när du sparar. Sedan kan du lägga till koder för valda dörrar.'}</p>
        ${d.id && !this.doors.some(door => door.profiles.some(ref => ref.id === d.id)) ? '<button class="danger" data-remove-person>Ta bort användare</button>' : ''}
        <div class="actions"><button data-act="cancel">Avbryt</button><button class="primary" data-act="save">Spara användare</button></div></section>`;
    }
    if (d.type === 'schedule') {
      const p=d.profile; const s=p.schedule||{mode:'permanent'};
      const days=['Mån','Tis','Ons','Tor','Fre','Lör','Sön'];
      return `<section class="modal"><h2>Schema: ${escapeHtml(p.name)}</h2>
        <p class="alert"><strong>Pilot:</strong> Datumintervall kan efter särskilt godkännande användas för en automatisk engångs-RADERING vid sluttid. Starttid aktiverar ingen kod. Veckoscheman verkställs inte.</p>
        <label>Typ<select id="sched-mode"><option value="permanent" ${s.mode==='permanent'?'selected':''}>Ingen tidsbegränsning</option><option value="range" ${s.mode==='range'?'selected':''}>Från–till, datum och tid</option><option value="weekly" ${s.mode==='weekly'?'selected':''}>Veckoschema</option></select></label>
        <div id="sched-range" style="display:${s.mode==='range'?'block':'none'}">
          ${renderDateTimeParts('sched-start',s.mode==='range'?s.start:'','Start – lämna allt tomt för nu')}
          ${renderDateTimeParts('sched-end',s.mode==='range'?s.end:'','Slut')}
          <p class="fine">Väljer du bara en timme eller minut fylls övriga tomma fält med dagens datum och aktuell tid i Stockholm. Du kan alltid ändra de föreslagna värdena. Helt tom start = nu när du sparar. Tidigare sparade värden behålls.</p>
          <p class="warning" data-schedule-error role="alert"></p>
        </div>
        <div id="sched-weekly" style="display:${s.mode==='weekly'?'block':'none'}"><div class="weekdays">${days.map((name,i)=>`<label style="display:inline-flex;align-items:center;margin:5px"><input type="checkbox" style="width:auto;margin-right:5px" data-weekday value="${i}" ${(s.days||[]).includes(i)?'checked':''}>${name}</label>`).join('')}</div><label>Från klockan<input id="sched-start-time" type="time" value="${escapeHtml(s.mode==='weekly'?s.start_time:'09:00')}"></label><label>Till klockan<input id="sched-end-time" type="time" value="${escapeHtml(s.mode==='weekly'?s.end_time:'17:00')}"></label><p class="fine">Övernattsscheman stöds inte i denna förhandsversion.</p></div>
        <div class="actions"><button data-act="cancel">Avbryt</button><button class="primary" data-act="saveschedule">Spara schema</button></div></section>`;
    }
    const p = d.profile;
    const add = d.operation === 'add';
    return `<section class="modal"><h2>${add?'Programmera PIN':'Återkalla PIN'}</h2>
      <p><strong>${escapeHtml(p.name)}</strong> · ${escapeHtml(this.data.lock_name)} · användarplats ${escapeHtml(p.slot)}</p>
      ${add?'<label>Ny PIN (visas inte)<input id="pin-input" type="password" inputmode="numeric" autocomplete="new-password" placeholder="4–8 siffror (enligt låsets gränser)"></label>':''}
      <p class="warning">${add?'Befintlig kod på denna plats kan skrivas över.':'För äldre koder måste du själv kontrollera att platsnumret hör till rätt person.'} Panelen uppdateras automatiskt när låset kvitterar ändringen.</p>
      <div class="actions"><button data-act="cancel">Avbryt</button><button class="${add?'primary':'danger'}" data-act="submitpin">${add?'Skicka PIN':'Radera PIN'}</button></div>
    </section>`;
  }
  render() {
    // Preserve native <details> state before replacing the shadow DOM.
    const existingHistory = this.shadowRoot?.querySelector('[data-history]');
    if (existingHistory) this.historyOpen = existingHistory.open;
    const existingDiagnostics = this.shadowRoot?.querySelector('[data-diagnostics]');
    if (existingDiagnostics) this.diagnosticsOpen = existingDiagnostics.open;
    for (const section of this.shadowRoot.querySelectorAll('details[data-profile-section]')) {
      const key = section.dataset.profileSection;
      if (section.open) this.openProfileSections.add(key);
      else this.openProfileSections.delete(key);
    }

    const d = this.data;
    const doors = this.doors;
    const profiles = this.people;
    const doorState = door => {
      const pin = door.pin_status || {};
      const expiry = door.expiry_job;
      const uncertain = Boolean(door.pin_blocked);
      const blocked = uncertain || ['armed', 'submitted', 'uncertain', 'confirmed'].includes(expiry?.state) || pin.state === 'awaiting_ack';
      return {pin, expiry, blocked, uncertain, deleting:door.profile_delete_intent};
    };
    const eligibilityTexts = {expiry_exists:'En annan tidsstyrning är aktiv eller behöver avslutas',guest_or_service_only:'Välj kategori Gäst eller Hantverkare via Redigera',invalid_schedule:'Schemat är ogiltigt – öppna Schema och spara igen',date_range_only:'Välj Datumintervall under Schema',not_inside_window:'Starttiden måste ha passerat och sluttiden ligga i framtiden',expiry_window_limits:'Sluttiden måste ligga minst 2 minuter och högst 30 dagar framåt',pin_not_managed:'PIN måste vara kvitterad genom profilhanteringen'};
    const inventoryText = {
      managed: 'PIN programmerad – kvitterad',
      cleared_ack: 'PIN-radering kvitterad (senaste kända status)',
      marked_empty: 'PIN-plats manuellt markerad tom – ej avläst från låset',
      unknown: 'PIN-status okänd – ingen bekräftad profil-PIN'
    };
    const activePhysical = p => physicalRows(p).filter(r => !pendingCredential(r));
    const profileStatus = (p, door) => {
      const {pin, expiry, deleting} = doorState(door);
      const rfidIssue = door.rfid_operation && (p.rfid_tags || []).some(t => t.id === door.rfid_operation.credential_id);
      const pinIssue = pin.slot === p.slot && ['awaiting_ack','uncertain_timeout','publish_uncertain'].includes(pin.state);
      const expiryIssue = expiry?.profile_id === p.id && ['uncertain','failed_open'].includes(expiry.state);
      const deleteIssue = deleting?.profile_id === p.id;
      if (pinIssue || rfidIssue || expiryIssue || deleteIssue) return {key:'attention', label:'Kontrollera', symbol:'!'};
      if (physicalRows(p).some(pendingCredential)) return {key:'attention', label:'Pågår', symbol:'…'};
      const externalCount = (p.external_access || []).length;
      if (p.managed || activePhysical(p).length || externalCount) return {key:'active', label:'Aktiv', symbol:'✓'};
      return {key:'inactive', label:'Ingen access', symbol:'–'};
    };
    const personSummary = person => {
      const states = [];
      const methods = new Set();
      let active = 0;
      for (const door of doors) {
        const row = door.profiles.find(p => p.id === person.id);
        if (!row) continue;
        states.push(profileStatus(row, door));
        const physical = activePhysical(row);
        if (row.managed || physical.length) active++;
        if (row.managed) methods.add('PIN');
        for (const credential of physical) methods.add(methodLabel(credential.method));
        active += (row.external_access || []).length;
        if (row.external_access?.length) methods.add('extern');
      }
      const status = states.find(s => s.key === 'attention') || states.find(s => s.key === 'active') || states[0] || {key:'inactive', label:'Ingen access', symbol:'–'};
      return {status, summary:active ? `${active} lås · ${[...methods].join(' + ')}` : 'Ingen aktiv access'};
    };
    const scheduleText = (p) => {
      const s = p.schedule || {mode:'permanent'};
      if (s.mode === 'range') return `${s.start || 'nu'} → ${s.end || 'okänt slut'}`;
      if (s.mode === 'weekly') {
        const days = ['Mån','Tis','Ons','Tor','Fre','Lör','Sön'];
        return `${(s.days || []).map(i => days[i]).filter(Boolean).join(', ') || 'Veckoschema'} · ${s.start_time || '–'}–${s.end_time || '–'}`;
      }
      return 'Ingen tidsbegränsning definierad';
    };
    const avatarHtml = (p) => {
      const state = p.person_entity_id ? this._hass?.states?.[p.person_entity_id] : null;
      const picture = state?.attributes?.entity_picture;
      const initial = escapeHtml((p.name || '?').slice(0,1).toUpperCase());
      return picture
        ? `<img src="${escapeHtml(picture)}" alt="" loading="lazy">`
        : `<span aria-hidden="true">${initial}</span>`;
    };
    const renderProfileTile = (p) => {
      const {status, summary} = personSummary(p);
      const expanded = this.expandedProfileId === p.id;
      return `<button type="button" class="person-tile status-${status.key}" data-profile-toggle="${escapeHtml(p.id)}" aria-expanded="${expanded?'true':'false'}" aria-label="${escapeHtml(p.name)} – ${escapeHtml(status.label)}">
        <span class="avatar-wrap"><span class="person-avatar">${avatarHtml(p)}</span><span class="status-badge status-${status.key}" aria-hidden="true">${status.symbol}</span></span>
        <span class="person-name">${escapeHtml(p.name)}</span>
        <span class="person-summary">${escapeHtml(summary)}</span>
        <span class="status-text status-${status.key}">${escapeHtml(status.label)}</span>
      </button>`;
    };
    const sectionAttributes = key => `data-profile-section="${escapeHtml(key)}"${this.openProfileSections.has(key) ? ' open' : ''}`;
    const credentialRows = (door, p, tag) => {
      const {blocked, pin} = doorState(door);
      const row = (label, slot, state, actions) => `<tr data-door-entry="${escapeHtml(door.entry_id)}">
        ${tag ? '' : `<td>${escapeHtml(label)}</td>`}<td>${escapeHtml(door.lock_name)}</td><td>${escapeHtml(padSlot(slot))}</td>
        <td>${escapeHtml(state)}</td><td>${actions}</td></tr>`;
      const rows = [];
      if (!tag && (p.managed || (p.pin_assigned && pin.slot === p.slot && (door.pin_blocked || pin.state === 'awaiting_ack')))) {
        const disabled = blocked || !door.supports_pin ? 'disabled' : '';
        const buttons = p.managed ? `<button ${disabled} data-pin="${escapeHtml(p.id)}" data-op="add">Byt PIN</button>
          <button class="danger" ${disabled} data-pin="${escapeHtml(p.id)}" data-op="delete">Återkalla PIN</button>` : '';
        const status = pin.slot === p.slot && pin.state === 'awaiting_ack' ? 'Väntar på kvittens' :
          door.pin_blocked && pin.slot === p.slot ? 'Kontrollera vid dörren' : 'Aktiv';
        rows.push(row('PIN', p.slot, status, buttons));
      }
      for (const t of physicalRows(p)) {
        const ownerTagId = t.method === 'rfid' ? (t.tag_id ?? t.id) : undefined;
        if (ownerTagId !== tag?.id) continue;
        const olderSlot = tag && t.slot !== p.user_id;
        const action = olderSlot ? 'Visa guide för platsbyte' : pendingCredential(t) ? 'Visa guide' : 'Hantera';
        const button = `<button data-guide="${escapeHtml(t.id)}" data-profile="${escapeHtml(p.id)}">${action}</button>`;
        const state = {reserved:'Reserverad', slot_occupied:'Platsen är upptagen', awaiting_unlock:'Väntar på provupplåsning', verified:'Verifierad med provupplåsning', linked_unverified:'Ingen bekräftad provupplåsning'}[t.state] || 'Okänd status';
        rows.push(row(t.label ? `${methodLabel(t.method)} · ${t.label}` : methodLabel(t.method), t.slot, state, button));
      }
      return rows.join('');
    };
    const renderAccessSettings = (d, p) => {
      const {expiry, blocked} = doorState(d);
      const section = name => sectionAttributes(`${d.entry_id}/${p.id}/${name}`);
      const scheduleIsPreview = p.schedule?.mode === 'weekly' || (p.schedule?.mode === 'range' && expiry?.profile_id !== p.id);
      return `<div data-door-entry="${escapeHtml(d.entry_id)}"><div class="lock-card">
          <strong>${escapeHtml(d.lock_name)}</strong><p class="fine">${escapeHtml(scheduleText(p))}</p>
          ${scheduleIsPreview ? `<p class="inline-note">Schemat är sparat som policy/förhandsvisning och styr inte automatiskt access${p.schedule?.mode==='range'?' förrän en engångsradering uttryckligen aktiveras':''}.</p>` : ''}
          <div class="access-actions">
            <button data-remove-access="${escapeHtml(p.id)}">Ta bort åtkomst på denna dörr</button>
            <button data-schedule="${escapeHtml(p.id)}">Schema</button>
            ${p.schedule?.mode === 'range' && expiry?.profile_id!==p.id ? `<button ${p.expiry_eligibility || blocked || expiry ? 'disabled' : `class="primary" data-expiry-arm="${escapeHtml(p.id)}"`}>Aktivera automatisk sluttid</button>` : ''}
          </div>
          ${!d.supports_pin ? '<p class="fine">Väntar på en enhetslista där låset stöder programmering av PIN.</p>' : ''}
          ${!p.managed && p.pin_assigned !== false ? `<details class="advanced" ${section('legacy-pin')}><summary>Avancerat – äldre PIN</summary><p class="fine">Låset kan innehålla en tidigare programmerad PIN. En tom-markering är endast en lokal anteckning.</p><button class="danger" ${blocked || !d.supports_pin?'disabled':''} data-pin="${escapeHtml(p.id)}" data-op="delete">Återkalla äldre PIN på plats ${escapeHtml(p.slot)}</button><button ${blocked?'disabled':''} data-mark-empty="${escapeHtml(p.id)}">Markera PIN-plats som tom</button></details>` : ''}
        </div>
        ${(d?.locks || []).filter(lock => lock.management === 'external').map(lock => {
          const marked = (p.external_access || []).includes(lock.id);
          return `<div class="lock-card external-lock-card">
            <div class="lock-card-head"><div><span class="lock-icon" aria-hidden="true">⌂</span><strong>${escapeHtml(lock.name)}</strong></div><span class="access-pill ${marked?'status-active':'status-inactive'}">${marked?'Markerad access':'Ingen markerad access'}</span></div>
            <div class="access-facts">
              <div><span>Hantering</span><strong>Extern</strong><small>${escapeHtml(lock.provider || 'Extern tjänst')}</small></div>
              <div><span>Status</span><strong>${marked?'Access markerad':'Ingen access markerad'}</strong><small>Ej verifierad av integrationen</small></div>
              <div><span>Styrning</span><strong>Avstängd</strong><small>Inga låskommandon kan skickas</small></div>
            </div>
            <p class="inline-note">Den här uppgiften är endast lokal dokumentation. Nimly Access Manager läser eller ändrar inte ${escapeHtml(lock.name)}.</p>
            <div class="access-actions"><button data-external-access="${escapeHtml(lock.id)}" data-profile-id="${escapeHtml(p.id)}" data-has-access="${marked?'false':'true'}">${marked?'Ta bort accessmarkering':'Markera att access finns'}</button></div>
          </div>`;
        }).join('')}
        <details class="profile-tech" ${section('technical')}><summary>Tekniska detaljer</summary><dl><div><dt>PIN-plats</dt><dd>${escapeHtml(p.slot)}</dd></div><div><dt>HA Person</dt><dd>${escapeHtml(p.person_entity_id || 'Ingen koppling')}</dd></div><div><dt>PIN-register</dt><dd>${p.pin_assigned === false ? 'Ingen PIN tillagd' : escapeHtml(inventoryText[p.pin_inventory_state] || inventoryText.unknown)}</dd></div><div><dt>Schemafönster</dt><dd>${escapeHtml(p.schedule_preview?.window || 'not_configured')}</dd></div></dl></details>
      </div>`;
    };
    const renderExpandedProfile = p => {
      const {status, summary} = personSummary(p);
      const access = doors.map(door => [door, door.profiles.find(row => row.id === p.id)]).filter(([, row]) => row);
      const target = p.unlock_notify_target;
      let alertStatus = p.legacy_unlock_notify_targets ? 'Olika mottagare per dörr' : 'Avstängd';
      if (target) {
        alertStatus = targetLabel(target);
        const rules = this.notificationRules(p.id);
        if (!rules.length || rules.some(rule => rule.state !== 'on')) alertStatus += ' · kontrollera automationen';
        if (!notificationTargets(this._hass).includes(target)) alertStatus += ' · mottagaren är otillgänglig';
      }
      const rows = access.map(([door, row]) => credentialRows(door, row)).join('');
      const table = (body, isTag = false) => `<div class="diag-table-wrap"><table><thead><tr>${isTag ? '' : '<th>Behörighet</th>'}<th>Dörr</th><th>${isTag ? 'Sparad plats' : 'Plats'}</th><th>Status</th><th>Åtgärd</th></tr></thead><tbody>${body}</tbody></table></div>`;
      const tags = (p.tags || []).map(tag => {
        const grants = access.map(([door, row]) => credentialRows(door, row, tag)).join('');
        const owner = `data-profile="${escapeHtml(p.id)}"`;
        return `<section class="lock-card"><strong>${escapeHtml(tag.label)}</strong>
          <p>Vid ny registrering används plats ${escapeHtml(padSlot(p.user_id))} (personens användar-ID).</p>
          ${grants ? table(grants, true) : '<p class="fine">Ingen dörr tilldelad</p>'}
          ${access.some(([, row]) => hasOlderTagSlot(row, tag.id)) ? '<p class="inline-note">Följ guiden för platsbyte innan du lägger till en dörr för brickan.</p>' : ''}
          <div class="access-actions">
            ${this.credentialDoors('rfid', p.id, tag.id).length ? `<button data-tag-door="${escapeHtml(tag.id)}" ${owner}>Lägg till dörr</button>` : ''}
            ${grants ? '' : `<button data-remove-tag="${escapeHtml(tag.id)}" ${owner}>Ta bort bricka</button>`}
          </div></section>`;
      }).join('');
      return `<section class="profile-expanded" aria-label="Detaljer för ${escapeHtml(p.name)}">
        <div class="expanded-head">
          <div><p class="eyebrow">Användar-ID ${escapeHtml(padSlot(p.user_id))}</p><h3>${escapeHtml(p.name)}</h3><p class="expanded-summary">${escapeHtml(summary)}</p></div>
          <div class="expanded-head-actions"><span class="status-pill status-${status.key}">${escapeHtml(status.label)}</span><button type="button" data-profile-toggle="${escapeHtml(p.id)}" aria-label="Stäng ${escapeHtml(p.name)}">Stäng</button></div>
        </div>

        <div class="access-actions">
          <button data-new-tag="${escapeHtml(p.id)}">Lägg till bricka</button>
          ${[['pin','Lägg till kod'], ['fingerprintsensor','Lägg till fingeravtryck']]
            .filter(([method]) => this.credentialDoors(method, p.id).length)
            .map(([method,label]) => `<button data-grant="${method}" data-profile="${escapeHtml(p.id)}">${label}</button>`).join('')}
          <button data-edit="${escapeHtml(p.id)}">Redigera användare</button>
        </div>
        <div class="credential-row"><span>Notis vid upplåsning · ${escapeHtml(alertStatus)}</span><button data-notifications="${escapeHtml(p.id)}">Ändra notis</button></div>
        ${rows ? table(rows) : ''}
        ${tags ? `<h4>Brickor</h4>${tags}` : ''}
        ${access.length ? `<details class="advanced" ${sectionAttributes(`person/${p.id}/settings`)}><summary>Åtkomstinställningar</summary>
          ${access.map(([door,row]) => renderAccessSettings(door, row)).join('')}</details>` : ''}
      </section>`;
    };
    // Legacy 'other' is displayed as Familj without altering stored credentials.
    const groupDefs = [
      {key:'family', title:'Familj', matches:p=>p.category==='family' || p.category==='other' || !['guest','service'].includes(p.category)},
      {key:'guest', title:'Gäster', matches:p=>p.category==='guest'},
      {key:'service', title:'Hantverkare', matches:p=>p.category==='service'},
    ];
    const groups = groupDefs.map(group => {
      const members = profiles.filter(group.matches).sort((a,b)=>String(a.name||'').localeCompare(String(b.name||''),'sv',{sensitivity:'base'}));
      const expanded = members.find(p => p.id === this.expandedProfileId);
      return `<section class="people-group"><div class="group-heading"><h2>${group.title}</h2><span>${members.length}</span></div>
        ${members.length ? `<div class="people-grid">${members.map(renderProfileTile).join('')}</div>${expanded ? renderExpandedProfile(expanded) : ''}` : '<p class="empty-group">Inga användare i den här gruppen.</p>'}
      </section>`;
    }).join('');
    const renderPinAlert = (door, pin) => {
      const operation = pin.kind === 'delete' ? 'Radering' : 'Programmering';
      const title = `${operation} av PIN på plats ${escapeHtml(padSlot(pin.slot))}`;
      const wait = door.pin_verify_wait;
      if (pin.state === 'awaiting_ack' || wait > 0) {
        return `<section class="system-alert"><strong>${title}</strong><p>Väntar på låsets kvittens.</p>
          ${wait > 0 ? `<p class="fine">Om kvittensen uteblir kan du bekräfta resultatet manuellt om cirka ${escapeHtml(wait)} s.</p>` : ''}</section>`;
      }
      const deleting = pin.kind === 'delete';
      return `<section class="system-alert"><strong>${title} · kvittens saknas</strong>
        <p>Prova ${deleting ? 'den tidigare' : 'den nya'} koden med öppen dörr och välj vad som hände.</p>
        <div class="actions"><button data-verify="${deleting ? 'no' : 'yes'}">Koden låser upp</button>
        <button data-verify="${deleting ? 'yes' : 'no'}">Koden avvisas</button></div></section>`;
    };
    const renderDoorAlerts = d => {
      const {pin, expiry, blocked, deleting} = doorState(d);
      if (!(expiry || blocked || d.rfid_operation || deleting || (d.inventory_received && !d.present))) return '';
      return `<section data-door-entry="${escapeHtml(d.entry_id)}"><h2>${escapeHtml(d.lock_name)}</h2>
      ${d && !d.discovery_only && d.inventory_received && !d.supported && !d.present ? '<p class="muted">Det valda låset saknas i den senaste enhetslistan från Zigbee2MQTT.</p>' : ''}
      ${expiry?`<section class="system-alert"><strong>Tidsstyrd engångsåterkallelse · ${escapeHtml(expiry.state)}</strong><p class="warning">Plats ${escapeHtml(expiry.slot)} · planerat slut ${escapeHtml(expiry.end)} (Stockholm). ${expiry.state==='armed'?'Koden fungerar tills sluttiden.':expiry.state==='submitted'?'Raderingskommando har försökts. Väntar på kvittens.':expiry.state==='confirmed'?'Radering kvitterad eller fysiskt verifierad.':expiry.state==='uncertain'?'Koden kan fortfarande fungera. Kontrollera vid dörren.':'Koden kan fortfarande fungera och måste återkallas manuellt.'}</p><div class="actions">${expiry.state==='uncertain'?'<button data-expiry-reconcile="yes">Verifierad: fungerar inte</button><button data-expiry-reconcile="no">Verifierad: fungerar</button>':''}${['armed','confirmed','failed_open'].includes(expiry.state)?'<button data-act="expiry-clear">'+(expiry.state==='armed'?'Avbryt automatisk radering':'Avsluta ärendet')+'</button>':''}</div></section>`:''}
      ${(blocked && !expiry) || (expiry?.state === 'failed_open' && (d.pin_verify_wait != null || pin.state === 'awaiting_ack')) ? renderPinAlert(d, pin) : ''}
      ${d?.rfid_operation ? `<section class="system-alert"><strong>RFID-radering kräver fysisk kontroll</strong><p class="warning">Plats ${escapeHtml(d.rfid_operation.slot)} · ${escapeHtml(d.rfid_operation.state)}. Vänta minst två minuter och testa med öppen dörr.</p><div class="actions"><button data-rfid-resolve="yes">Verifierad: brickan fungerar inte</button><button data-rfid-resolve="no">Verifierad: brickan fungerar</button></div></section>`:''}
      ${deleting?`<section class="system-alert"><strong>Återkallelse av dörråtkomst pågår</strong><p class="warning">Radering av kodplats ${escapeHtml(deleting.slot)} har begärts. Väntar på kvittens eller fysisk verifiering av PIN-raderingen.</p><div class="actions"><button data-act="cancel-delete" ${blocked?'disabled':''}>Avbryt borttagningsbegäran</button></div></section>`:''}
      </section>`;
    };
    const renderDiagnostics = d => {
      const pin = d.pin_status || {};
    const diagnosticsRows = (d?.expiry_diagnostics || []).length
      ? `<div class="diag-table-wrap"><table><thead><tr><th>Tid</th><th>Användare</th><th>Händelse</th><th>PIN-plats</th><th>Orsak</th></tr></thead>
         <tbody>${[...d.expiry_diagnostics].reverse().map(row => `<tr>
           <td>${escapeHtml(new Date(row.at).toLocaleString('sv-SE', {timeZone:this._hass?.config?.time_zone}))}</td>
           <td>${escapeHtml(row.profile_name || 'Namn saknas')}</td>
           <td>${escapeHtml(expiryEventLabels[row.event] ?? row.event)}</td>
           <td>${escapeHtml(row.slot ?? '–')}</td><td>${escapeHtml(row.reason || '–')}</td>
         </tr>`).join('')}</tbody></table></div>`
      : '<p class="muted">Ingen diagnostik sparad ännu.</p>';

      return `<section data-door-entry="${escapeHtml(d.entry_id)}"><div class="diag-grid"><div><span>Lås</span><strong>${escapeHtml(d?.lock_name || '–')}</strong></div><div><span>Modell</span><strong>${escapeHtml(d?.model || 'Okänd')}</strong></div><div><span>Batteri</span><strong>${d?.battery==null?'–':escapeHtml(d.battery)+' %'}</strong></div><div><span>LQI</span><strong>${d?.linkquality==null?'–':escapeHtml(d.linkquality)}</strong></div><div><span>Låsstatus</span><strong>${escapeHtml(d.lock_state || 'Okänt')}</strong></div><div><span>PIN-operation</span><strong>${escapeHtml(pin.state || 'Okänd')}</strong></div><div><span>Användare</span><strong>${d.profiles.length}</strong></div><div><span>Senaste RFID</span><strong>${d?.last_rfid_event ? `Plats ${escapeHtml(d.last_rfid_event.slot ?? 'okänd')}` : 'Ingen observerad'}</strong></div></div><div class="people-shell-head"><div><strong>Automatisk återkallelse av PIN</strong><p class="fine">De senaste 40 stegen visar vems PIN som skulle återkallas, när kommandot skickades och om låset kvitterade raderingen.</p></div><button data-act="refresh-diagnostics">Uppdatera</button></div>${diagnosticsRows}<p class="pilot-note">Scheman är policy/förhandsvisning. Endast en uttryckligen aktiverad datumperiod för gäst/hantverkare kan automatiskt radera en redan installerad PIN vid slutdatumet. Ingen automatisk aktivering. PIN-siffror visas eller sparas inte i panelen. RFID återkallas separat och kräver fysisk verifiering.</p></section>`;
    };
    this.shadowRoot.innerHTML = `<style>
      :host{display:block;box-sizing:border-box;color:var(--primary-text-color,#17202b);background:var(--primary-background-color,#fff);min-height:100vh;font-family:var(--paper-font-body1_-_font-family,Arial,sans-serif)}
      *{box-sizing:border-box}.wrap{max-width:980px;margin:0 auto;padding:22px 18px 72px}header{display:flex;justify-content:space-between;align-items:flex-start;gap:14px;margin-bottom:20px}h1{font-size:27px;margin:0 0 4px;letter-spacing:-.02em}h2{font-size:19px;margin:0}h3{font-size:22px;margin:2px 0 4px}.muted,.fine{color:var(--secondary-text-color,#68727e);font-size:13px}.fine{line-height:1.55}.eyebrow{text-transform:uppercase;letter-spacing:.08em;font-size:11px;font-weight:700;color:var(--secondary-text-color,#68727e);margin:0}.header-actions{display:flex;gap:8px;align-items:center;flex-wrap:wrap;justify-content:flex-end}.lock-summary{display:inline-flex;align-items:center;gap:7px;padding:8px 10px;border-radius:999px;background:var(--secondary-background-color,#f1f3f5);font-size:12px;white-space:nowrap}.lock-dot{width:8px;height:8px;border-radius:50%;background:#2d9b63}.lock-dot.unknown{background:#9aa3ad}
      button{cursor:pointer;background:var(--secondary-background-color,#f1f3f5);border:1px solid var(--divider-color,#ccd3da);border-radius:10px;padding:9px 12px;color:var(--primary-text-color,#17202b);font:inherit;font-size:13px}button:hover{filter:brightness(.98)}button:disabled{opacity:.42;cursor:not-allowed}.primary{background:var(--primary-color,#1679c5);color:white;border-color:var(--primary-color,#1679c5)}.danger{color:#c33b3b}.compact{padding:6px 8px;font-size:12px}.alert,.system-alert{padding:12px 14px;border-radius:11px;background:var(--secondary-background-color,#f3f3f3);margin:10px 0;font-size:13px;line-height:1.5}.warning{font-size:13px;line-height:1.6;color:var(--secondary-text-color,#68727e)}
      .people-shell{border:1px solid var(--divider-color,#d9dde2);background:var(--card-background-color,#fff);border-radius:18px;padding:18px}.people-shell-head{display:flex;align-items:center;justify-content:space-between;gap:12px;margin-bottom:5px}.people-shell-head p{margin:4px 0 0}.people-group{padding:18px 0;border-top:1px solid var(--divider-color,#e2e5e8)}.people-group:first-of-type{border-top:0}.group-heading{display:flex;align-items:center;gap:7px;margin-bottom:12px}.group-heading span{font-size:12px;color:var(--secondary-text-color,#68727e);background:var(--secondary-background-color,#f1f3f5);padding:3px 7px;border-radius:999px}.empty-group{font-size:13px;color:var(--secondary-text-color,#68727e);margin:8px 0 0}
      .people-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(130px,1fr));gap:10px}.person-tile{border:0;background:transparent;padding:12px 7px;min-width:0;display:flex;flex-direction:column;align-items:center;text-align:center;border-radius:15px}.person-tile:hover,.person-tile[aria-expanded="true"]{background:var(--secondary-background-color,#f3f5f7);filter:none}.person-tile.status-inactive{opacity:.62}.avatar-wrap{position:relative;display:inline-block;margin-bottom:9px}.person-avatar{width:82px;height:82px;border-radius:50%;display:grid;place-items:center;overflow:hidden;background:var(--secondary-background-color,#e9edf1);font-size:28px;font-weight:700;border:2px solid var(--divider-color,#d9dde2)}.person-avatar img{width:100%;height:100%;object-fit:cover;display:block}.status-badge{position:absolute;right:1px;bottom:2px;width:23px;height:23px;border-radius:50%;display:grid;place-items:center;border:3px solid var(--card-background-color,#fff);font-size:11px;font-weight:900;color:#fff}.status-active{--status-color:#23885a}.status-attention{--status-color:#c27a16}.status-inactive{--status-color:#7f8994}.status-badge.status-active,.status-pill.status-active,.access-pill.status-active{background:#23885a}.status-badge.status-attention,.status-pill.status-attention,.access-pill.status-attention{background:#c27a16}.status-badge.status-inactive,.status-pill.status-inactive,.access-pill.status-inactive{background:#7f8994}.person-name{font-size:14px;font-weight:700;line-height:1.25;max-width:100%;overflow:hidden;text-overflow:ellipsis}.person-summary{font-size:11px;color:var(--secondary-text-color,#68727e);margin-top:3px;line-height:1.3}.status-text{font-size:11px;font-weight:700;margin-top:4px}.status-text.status-active{color:#23885a}.status-text.status-attention{color:#b66f11}.status-text.status-inactive{color:var(--secondary-text-color,#68727e)}
      .profile-expanded{margin-top:14px;border:1px solid var(--divider-color,#d5dae0);border-radius:16px;padding:16px;background:var(--primary-background-color,#fff);animation:reveal .16s ease-out}@keyframes reveal{from{opacity:.35;transform:translateY(-4px)}to{opacity:1;transform:none}}.expanded-head{display:flex;justify-content:space-between;gap:12px;align-items:flex-start;margin-bottom:14px}.expanded-head-actions{display:flex;gap:8px;align-items:center}.expanded-summary{margin:0;color:var(--secondary-text-color,#68727e);font-size:13px}.status-pill,.access-pill{display:inline-flex;align-items:center;border-radius:999px;padding:5px 9px;color:#fff;font-size:11px;font-weight:700;white-space:nowrap}.lock-card{border:1px solid var(--divider-color,#d9dde2);border-radius:14px;padding:14px;background:var(--card-background-color,#fff)}.profile-expanded .lock-card{margin-top:12px}.door-choice{display:flex;align-items:center;gap:8px}.door-choice input{width:auto}.external-lock-card{margin-top:12px}.lock-card-head{display:flex;justify-content:space-between;align-items:center;gap:10px;margin-bottom:12px}.lock-card-head>div{display:flex;align-items:center;gap:8px}.lock-icon{font-size:20px}.access-facts{display:grid;grid-template-columns:repeat(3,1fr);gap:9px}.access-facts>div{padding:11px;background:var(--secondary-background-color,#f4f6f7);border-radius:11px;min-width:0}.access-facts span,.access-facts small{display:block;color:var(--secondary-text-color,#68727e);font-size:11px}.access-facts strong{display:block;font-size:13px;margin:4px 0;overflow-wrap:anywhere}.good{color:#23885a}.quiet{color:var(--secondary-text-color,#68727e)}.inline-note{font-size:12px;color:var(--secondary-text-color,#68727e);line-height:1.5;margin:12px 0 0}.credential-list{margin-top:12px;padding-top:12px;border-top:1px solid var(--divider-color,#e2e5e8);font-size:13px}.credential-row{display:flex;justify-content:space-between;align-items:center;gap:8px;margin-top:8px}.access-actions{display:flex;gap:7px;flex-wrap:wrap;margin-top:14px}.advanced,.profile-tech{margin-top:12px;border:1px solid var(--divider-color,#d9dde2);border-radius:10px;padding:9px 11px}.advanced summary,.profile-tech summary{cursor:pointer;font-size:12px;font-weight:600}.advanced button{margin:8px 6px 0 0}.profile-tech dl{margin:10px 0 0;display:grid;grid-template-columns:repeat(2,1fr);gap:8px}.profile-tech dl div{background:var(--secondary-background-color,#f4f6f7);padding:8px;border-radius:8px}.profile-tech dt{font-size:10px;text-transform:uppercase;letter-spacing:.05em;color:var(--secondary-text-color,#68727e)}.profile-tech dd{font-size:12px;margin:3px 0 0;overflow-wrap:anywhere}
      .modal{max-width:560px;margin:12px 0;border:1px solid var(--divider-color,#d9dde2);background:var(--card-background-color,#fff);border-radius:16px;padding:20px}.modal h2{margin-bottom:15px}.modal label{display:block;font-size:13px;font-weight:600;margin:12px 0}.modal input,.modal select{width:100%;display:block;margin-top:6px;padding:12px;border:1px solid var(--divider-color,#ccd3da);border-radius:9px;background:var(--primary-background-color,#fff);color:var(--primary-text-color,#17202b);font:inherit}.actions{display:flex;gap:7px;flex-wrap:wrap;justify-content:flex-end;margin-top:20px}.dateparts{display:grid;grid-template-columns:2fr 1fr 1fr;gap:8px;border:1px solid var(--divider-color,#d9dde2);border-radius:10px;padding:12px;margin:12px 0}.dateparts legend{font-size:13px;font-weight:600}.dateparts label{margin:0}.dateparts button{grid-column:1/-1;justify-self:start}
      .diagnostics{margin-top:18px;border:1px solid var(--divider-color,#d9dde2);border-radius:14px;background:var(--card-background-color,#fff);overflow:hidden}.diagnostics>summary{cursor:pointer;padding:15px 17px;font-weight:700;list-style:none;display:flex;align-items:center;justify-content:space-between}.diagnostics>summary::-webkit-details-marker{display:none}.diagnostics>summary::after{content:'›';font-size:24px;line-height:1;transform:rotate(90deg);transition:transform .15s}.diagnostics[open]>summary::after{transform:rotate(-90deg)}.diagnostic-body{border-top:1px solid var(--divider-color,#e2e5e8);padding:16px}.diag-grid{display:grid;grid-template-columns:repeat(4,1fr);gap:8px;margin-bottom:14px}.diag-grid div{background:var(--secondary-background-color,#f4f6f7);border-radius:9px;padding:9px}.diag-grid span{display:block;font-size:10px;text-transform:uppercase;color:var(--secondary-text-color,#68727e)}.diag-grid strong{display:block;font-size:12px;margin-top:3px}.diag-table-wrap{overflow-x:auto}.diag-table-wrap table{width:100%;border-collapse:collapse;text-align:left;font-size:12px}.diag-table-wrap th,.diag-table-wrap td{padding:7px;border-bottom:1px solid var(--divider-color,#e2e5e8);white-space:nowrap}.pilot-note{font-size:12px;color:var(--secondary-text-color,#68727e);line-height:1.55;margin:14px 2px 0}
      .device-controls{display:flex;align-items:center;gap:12px;flex-wrap:wrap;margin-bottom:16px}.device-controls select{font:inherit;max-width:100%}.history{margin-top:18px}.history select{max-width:100%;font:inherit;color:inherit;background:var(--card-background-color,#fff)}.history [data-history-more]{margin-top:10px}
      @media(max-width:650px){.wrap{padding:14px 10px 58px}header{align-items:center}h1{font-size:23px}.header-actions .lock-summary{display:none}.people-shell{padding:14px 10px}.people-grid{grid-template-columns:repeat(2,minmax(0,1fr));gap:4px}.person-tile{padding:10px 2px}.person-avatar{width:76px;height:76px}.profile-expanded{padding:12px}.expanded-head{align-items:center}.expanded-head-actions .status-pill{display:none}.access-facts{grid-template-columns:1fr}.access-actions button{flex:1 1 calc(50% - 7px)}.diag-grid{grid-template-columns:repeat(2,1fr)}.profile-tech dl{grid-template-columns:1fr}.dateparts{grid-template-columns:1fr 1fr}.dateparts label:first-of-type{grid-column:1/-1}}
      .door-overview{margin-bottom:20px}
      .door-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(min(158px,calc((100% - 10px) / 2)),1fr));gap:10px;margin-top:10px}
      .door-tile{--door-color:var(--secondary-text-color,#68727e);position:relative;display:grid;min-width:0}
      .door-main{display:flex;flex-direction:column;align-items:center;min-width:0;padding:16px 10px 14px;border:1px solid var(--divider-color,#ccd3da);border-radius:16px;background:var(--card-background-color,#fff);color:inherit;text-decoration:none;text-align:center;overflow-wrap:anywhere}
      .door-tile.door-secure{--door-color:var(--success-color,#23885a)}
      .door-tile.door-alert{--door-color:var(--error-color,#c43b3b)}
      a.door-main:hover{border-color:var(--door-color)}
      .door-main:focus-visible,.door-settings:focus-visible{outline:2px solid var(--primary-color,#1679c5);outline-offset:2px}
      .door-symbol{display:grid;place-items:center;width:56px;height:56px;margin-bottom:9px;border-radius:50%;color:var(--door-color);background:color-mix(in srgb,currentColor 12%,transparent)}
      .door-symbol ha-icon{--mdc-icon-size:34px;--icon-primary-color:var(--door-color);width:34px;height:34px}
      .door-settings{--mdc-icon-size:18px;position:absolute;inset-block-start:1px;inset-inline-end:1px;display:grid;place-items:center;width:44px;height:44px;padding:0;border:0;border-radius:50%;background:transparent;color:var(--secondary-text-color,#68727e)}
      .door-settings:hover{background:var(--secondary-background-color,#f1f3f5);color:var(--primary-text-color,#17202b)}
      .door-tile strong{font-size:15px;line-height:1.3}
      .door-status{margin-top:4px;color:var(--secondary-text-color,#68727e);font-size:12px;line-height:1.4}
    </style><div class="wrap">
      <header><div><h1>Nimly Access Manager</h1><p class="muted">1.0.0b13</p></div><div class="header-actions">
        ${(d?.entry_id || doors.length) && !this.dialog ? `<button data-devices ${this.loading?'disabled':''}>Lägg till lås</button>` : ''}
        <button data-act="refresh">Uppdatera</button></div></header>
      ${this.error?`<p class="alert" role="alert">${escapeHtml(this.error)}</p>`:''}${this.notice?`<p class="alert" role="status">${escapeHtml(this.notice)}</p>`:''}
      ${!this.dialog ? this.renderDoorOverview() : ''}
      ${!this.dialog ? doors.map(renderDoorAlerts).join('') : ''}
      ${this.dialog ? this.renderDialog() : !d ? '' : `<section class="people-shell"><div class="people-shell-head"><div><h2>Användare</h2><p class="muted">Tryck på en person för att visa access och inställningar.</p></div><button class="primary" data-act="create">+ Lägg till</button></div>${groups}</section>`}
      ${d && !d.discovery_only && !this.dialog ? this.renderHistory() : ''}
      ${doors.length && !this.dialog ? `<details class="diagnostics" data-diagnostics ${this.diagnosticsOpen ? 'open' : ''}><summary>Diagnostik och systeminformation</summary><div class="diagnostic-body">${doors.map(renderDiagnostics).join('')}</div></details>` : ''}

    </div>`;
    this.bindEvents();
    const mode = this.shadowRoot.querySelector('#sched-mode');
    mode?.addEventListener('change', () => {
      const r=this.shadowRoot.querySelector('#sched-range');
      const w=this.shadowRoot.querySelector('#sched-weekly');
      if(r) r.style.display = mode.value==='range'?'block':'none';
      if(w) w.style.display = mode.value==='weekly'?'block':'none';
    });
  }
}
if (!customElements.get('nimly-access-panel')) customElements.define('nimly-access-panel', NimlyAccessPanel);
