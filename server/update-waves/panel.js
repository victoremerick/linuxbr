'use strict';

const element = (id) => document.getElementById(id);
const labels = {
  authorized: 'Autorizada', completed: 'Concluída', failed: 'Falhou', restored: 'Restaurada',
  pending: 'Aguardando', expired: 'Expirada', received: 'Recebida', declined: 'Recusada',
  pilot: 'Piloto', general: 'Geral',
  promote: 'Promoção ao grupo geral', pause: 'Pausa', resume: 'Retomada',
  retire: 'Retirada da revisão', diagnostic: 'Diagnóstico solicitado',
  'delete-diagnostic': 'Diagnóstico descartado', 'assign-policy': 'Política atribuída',
  'clear-policy': 'Atribuição retirada', 'disable-device': 'Dispositivo desabilitado',
  'enable-device': 'Dispositivo habilitado',
  'set-window': 'Janela cadastrada', 'reschedule-window': 'Janela reagendada',
  'clear-window': 'Janela removida',
  'request-policy-review': 'Revisão de política solicitada',
  'approve-policy': 'Política crítica aprovada',
  'pause-policy': 'Entrega da política suspensa',
  'resume-policy': 'Entrega da política retomada',
  'export-audit': 'Auditoria exportada',
  'schedule-retirement': 'Retirada de dispositivo encaminhada',
  'confirm-retirement': 'Retirada de dispositivo confirmada',
  'diagnostic-revoked': 'Acesso ao diagnóstico encerrado pelo dispositivo',
  'fleet-enter': 'Entrada no grupo', 'fleet-exit': 'Saída do grupo',
  'set-device-attributes': 'Unidade e etiquetas atualizadas', 'set-fleet-group': 'Grupo dinâmico salvo',
  'delete-fleet-group': 'Grupo dinâmico removido', 'link-incident': 'Chamado vinculado',
  'issue-enrollment': 'Código de cadastro emitido', 'revoke-enrollment': 'Código de cadastro revogado',
  'redeem-enrollment': 'Equipamento cadastrado por código', used: 'Usado',
  'open-key-transition': 'Transição APT criada', 'advance-key-transition': 'Etapa de transição APT registrada',
  'issue-temporary-grant': 'Operação temporária autorizada', 'revoke-temporary-grant': 'Autorização revogada',
  'claim-temporary-grant': 'Autorização utilizada', 'finish-temporary-grant': 'Resultado da operação registrado',
  'prepare-device-certificate': 'Certificado de equipamento emitido',
  'activate-device-certificate': 'Identidade do equipamento confirmada',
  'reset-device-certificate': 'Credencial e certificado anteriores revogados',
  'request-quarantine': 'Isolamento solicitado', 'release-quarantine': 'Liberação de rede solicitada',
  'quarantine-active': 'Canal de gestão confirmado durante o isolamento',
  'quarantine-failed': 'Isolamento desfeito após falha',
  'quarantine-released': 'Encerramento de isolamento confirmado',
  'quarantine-local-release': 'Isolamento encerrado por um administrador local',
  revoked: 'Encerrada pelo usuário',
};
const editions = {desktop: 'Desktop', 'vm-server': 'VM Server'};
let currentRevision = null;
let busy = false;
let revisionsByName = new Map();
let canManageWindows = false;
let pauseTarget = null;
let editedGroup = null;
let editedDevice = null;
let editedIncident = null;
let keyTransition = null;
let grantDevice = null;
let quarantineDevice = null;
const isoSeconds = (value) => value.toISOString().replace(/\.\d+Z$/, 'Z');

async function api(path, payload) {
  const options = payload === undefined ? {} : {
    method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(payload),
  };
  const response = await fetch(path, options);
  const result = await response.json();
  if (!response.ok) throw new Error(result.error || 'Operação não concluída.');
  return result;
}

function addRow(table, cells) {
  const row = table.insertRow();
  for (const value of cells) row.insertCell().textContent = value ?? '—';
  return row;
}

function button(cell, label, action) {
  const control = document.createElement('button');
  control.type = 'button';
  control.textContent = label;
  control.addEventListener('click', action);
  cell.append(control);
}

function when(value) {
  return value ? new Date(value).toLocaleString('pt-BR') : '—';
}

function contact(value) {
  return when(value) + (!value || Date.now() - Date.parse(value) > 86400000 ? ' · sem contato recente' : '');
}

const utcDate = new Intl.DateTimeFormat('pt-BR', {
  dateStyle: 'short', timeStyle: 'medium', timeZone: 'UTC',
});

function windowRange(window) {
  return utcDate.format(new Date(window.starts_at)) + ' até ' +
    utcDate.format(new Date(window.ends_at)) + ' (UTC)';
}

function localOffset() {
  const minutes = -new Date().getTimezoneOffset();
  const absolute = Math.abs(minutes);
  const hours = String(Math.floor(absolute / 60)).padStart(2, '0');
  const remainder = String(absolute % 60).padStart(2, '0');
  return (minutes < 0 ? '-' : '+') + hours + ':' + remainder;
}

function selectedRevision() {
  return revisionsByName.get(element('revisions').value);
}

function updateWindowButtons() {
  const revision = selectedRevision();
  element('window-editor').disabled = busy || !canManageWindows || !revision;
  element('clear-window').disabled = !revision?.window;
  element('revision-packages').disabled = !revision;
}

async function showPackages() {
  const revision = selectedRevision();
  if (!revision) return;
  const dialog = element('package-dialog');
  const feedback = element('package-feedback');
  const scroll = element('package-scroll');
  const rows = element('package-rows');
  element('package-title').textContent = 'Pacotes da revisão ' + revision.name;
  scroll.hidden = true;
  rows.replaceChildren();
  feedback.textContent = 'Consultando pacotes…';
  dialog.showModal();
  try {
    const {packages} = await api('/v1/admin/revision-packages', {revision: revision.name});
    if (!dialog.open || revision.name !== selectedRevision()?.name) return;
    if (!packages) {
      feedback.textContent = 'Revisão anterior ao registro de versões e arquiteturas.';
      return;
    }
    for (const item of packages) {
      addRow(rows, [item.name, item.version, item.architecture, item.sha256]);
    }
    feedback.textContent = `${packages.length} pacote(s) no lote.`;
    scroll.hidden = false;
  } catch (error) {
    feedback.textContent = error.message;
  }
}

function showWindow() {
  const revision = selectedRevision();
  const window = revision?.window;
  element('window-summary').textContent = !revision ? 'Selecione uma revisão cadastrada.'
    : revision.name + ' · ' + (window ? windowRange(window) : 'Sem janela de manutenção.');
  element('window-start').value = window?.starts_at.slice(0, 19) || '';
  element('window-end').value = window?.ends_at.slice(0, 19) || '';
  element('window-offset').value = window ? '+00:00' : localOffset();
  updateWindowButtons();
}

async function refresh() {
  const state = await api('/v1/admin/status');
  const {active, revisions, devices, diagnostics, audit, policies, fleet_groups: groups,
    fleet_events: fleetEvents, incidents, enrollment, key_transition: transition,
    temporary_grants: grants = [], device_certificates: certificates = [], device_quarantine: quarantine = [],
    operator_role: role} = state;
  const releaseAllowed = role === 'admin' || role === 'release';
  const supportAllowed = role === 'admin' || role === 'support';
  canManageWindows = releaseAllowed;
  currentRevision = active.revision;
  const windowStates = {scheduled: 'Aguardando abertura da janela', open: 'Janela aberta', closed: 'Janela encerrada'};
  const windowState = windowStates[active.window_state];
  element('active').textContent = currentRevision
    ? currentRevision + ' · ' + (active.paused ? 'Pausada' : active.general ? 'Geral' : 'Piloto')
      + (windowState ? ' · ' + windowState : '')
    : 'Nenhuma revisão ativa.';
  revisionsByName = new Map(revisions.map((revision) => [revision.name, revision]));
  const choices = element('revisions');
  const selected = choices.value;
  choices.replaceChildren();
  for (const revision of revisions) {
    const option = document.createElement('option');
    option.value = revision.name;
    option.textContent = revision.name;
    choices.append(option);
  }
  if (revisions.some((revision) => revision.name === selected)) choices.value = selected;
  else if (revisionsByName.has(currentRevision)) choices.value = currentRevision;
  showWindow();
  const policyChoices = element('policies');
  const selectedPolicy = policyChoices.value;
  policyChoices.replaceChildren();
  for (const policy of policies) {
    const option = document.createElement('option');
    option.value = policy.name;
    option.textContent = policy.name;
    policyChoices.append(option);
  }
  if (policies.some((policy) => policy.name === selectedPolicy)) policyChoices.value = selectedPolicy;
  element('pilot').disabled = !releaseAllowed || !revisions.length;
  element('promote').disabled = !releaseAllowed || !currentRevision || !!active.general || !!active.paused;
  element('pause').disabled = !releaseAllowed || !currentRevision || !!active.paused;
  element('resume').disabled = !releaseAllowed || !currentRevision || !active.paused;
  element('retire').disabled = !releaseAllowed || !currentRevision;
  element('audit-export-controls').disabled = !['admin', 'audit'].includes(role);

  element('devices').replaceChildren();
  const certificateByDevice = new Map(certificates.map((entry) => [entry.device, entry]));
  const quarantineByDevice = new Map(quarantine.map((entry) => [entry.device, entry]));
  const certificateStates = {valid: 'Confirmado', renew: 'A renovar', expired: 'Vencido'};
  for (const device of devices) {
    const certificate = certificateByDevice.get(device.name);
    const isolation = quarantineByDevice.get(device.name);
    const row = addRow(element('devices'), [
      device.name, labels[device.wave], [editions[device.edition], device.release].filter(Boolean).join(' · ') || '—',
      [device.site, ...device.labels].filter(Boolean).join(' · ') || '—',
      device.free_bytes === null ? '—' : (device.free_bytes / 1073741824).toFixed(1) + ' GiB',
      device.reboot_pending === null ? '—' : device.reboot_pending ? 'Pendente' : 'Em dia',
      contact(device.last_contact), labels[device.state] || 'Aguardando', device.confirmed_revision,
      [device.profile, device.retirement_completed ? 'Retirado' : device.retirement_requested && 'Retirada pendente',
        device.policy_pending && 'Revisão pendente · ' + device.policy_pending,
        device.policy_paused_until && 'Suspensa até ' + when(device.policy_paused_until)].filter(Boolean).join('\n'),
      certificate ? certificateStates[certificate.state] + ' · Até ' + when(certificate.expires) + '\n…' +
        certificate.fingerprint.slice(-12) : 'Sem certificado confirmado',
      quarantineState(isolation),
    ]);
    if (certificate) row.cells[row.cells.length - 2].title = certificate.fingerprint;
    const actions = row.insertCell();
    if (device.enabled && !device.retirement_requested) {
      if (supportAllowed) button(actions, 'Solicitar diagnóstico', () => change('diagnostic', device.name));
      if (policies.length && ['admin', 'audit'].includes(role)) {
        button(actions, 'Simular política', () => simulatePolicy(device.name));
      }
      if (role === 'audit' && device.policy_pending) {
        button(actions, 'Aprovar política crítica', () => change('approve-policy', device.name,
          {profile: device.policy_pending}, 'Aprovar ' + device.policy_pending + ' para ' + device.name + '?'));
      }
      if (role === 'admin') {
        button(actions, 'Editar unidade e etiquetas', () => openDeviceMetadata(device));
        button(actions, 'Autorizar operação', () => openGrant(device.name));
        if (isolation?.desired === 'pending') {
          button(actions, 'Liberar rede', () => change('release-quarantine', device.name,
            {expected_id: isolation.id}, 'Encerrar o pedido de isolamento de ' + device.name + '?'));
        } else if (isolation?.enabled && Date.now() - Date.parse(isolation.checked) < 3600000) {
          button(actions, 'Solicitar isolamento', () => openQuarantine(device.name, isolation.id));
        }
        if (policies.length) button(actions, 'Atribuir política', () => change('assign-policy', device.name));
        if (device.profile) {
          button(actions, 'Retirar atribuição', () => change('clear-policy', device.name));
          if (device.policy_paused_until) {
            button(actions, 'Retomar política', () => change('resume-policy', device.name));
          } else {
            button(actions, 'Suspender política', () => openPolicyPause(device.name));
          }
        }
        button(actions, 'Desabilitar', () => change('disable-device', device.name));
        button(actions, 'Encaminhar retirada', () => change('schedule-retirement', device.name,
          {}, 'Encaminhar ' + device.name + ' para retirada? O computador precisará confirmar a remoção local.'));
      }
    } else if (role === 'admin' && !device.retirement_requested) {
      button(actions, 'Habilitar', () => change('enable-device', device.name));
    }
  }
  showFleet(groups, fleetEvents, role === 'admin');
  showEnrollment(enrollment, role === 'admin');
  showGrants(grants, role === 'admin');
  showKeyTransition(transition, releaseAllowed);
  showIncidents(incidents, supportAllowed);
  element('diagnostics').replaceChildren();
  for (const item of diagnostics) {
    const row = addRow(element('diagnostics'), [item.device, when(item.created),
      when(item.expires), labels[item.state]]);
    const actions = row.insertCell();
    if (supportAllowed && item.state === 'received') button(actions, 'Ver relatório', async () => {
      try {
        const report = await api('/v1/admin/report', {request_id: item.id});
        const preview = element('report');
        preview.textContent = JSON.stringify(report, null, 2);
        preview.hidden = false;
        preview.focus();
      } catch (error) { element('message').textContent = error.message; }
    });
    if (supportAllowed) button(actions, 'Descartar', () => change('delete-diagnostic', item.id));
  }
  element('audit').replaceChildren();
  for (const event of audit) addRow(element('audit'), [when(event.checked), event.actor,
    labels[event.action] || event.action, event.target]);
}

function showFleet(groups, events, canEdit) {
  element('new-fleet-group').hidden = !canEdit;
  const table = element('fleet-groups');
  table.replaceChildren();
  for (const group of groups) {
    const {edition, release, site, labels: tags} = group.criteria;
    const criteria = [edition && 'Edição · ' + editions[edition], release && 'Versão · ' + release,
      site && 'Unidade · ' + site, tags && 'Etiquetas · ' + tags.join(', ')].filter(Boolean).join(' | ');
    const row = addRow(table, [group.name, criteria, group.members.join(', ') || 'Nenhum equipamento']);
    const actions = row.insertCell();
    if (canEdit) {
      button(actions, 'Editar critérios', () => openGroup(group));
      button(actions, 'Remover grupo', () => change('delete-fleet-group', group.name,
        {expected_modified: group.modified}, 'Remover o grupo ' + group.name + '?'));
    }
  }
  if (!groups.length) addRow(table, ['Nenhum grupo cadastrado']).cells[0].colSpan = 4;
  const history = element('fleet-events');
  history.replaceChildren();
  for (const event of events) addRow(history, [when(event.checked), labels[event.action], event.target]);
  if (!events.length) addRow(history, ['Nenhuma alteração registrada']).cells[0].colSpan = 3;
}

function showIncidents(incidents, canEdit) {
  const table = element('incidents');
  table.replaceChildren();
  for (const incident of incidents) {
    const row = addRow(table, [incident.device, incident.revision, labels[incident.state],
      when(incident.first_seen), when(incident.last_seen), incident.reports, incident.ticket || 'Sem vínculo']);
    const actions = row.insertCell();
    if (canEdit) button(actions, incident.ticket ? 'Alterar chamado' : 'Vincular chamado', () => openIncident(incident));
  }
  if (!incidents.length) addRow(table, ['Nenhuma falha informada']).cells[0].colSpan = 8;
}

function showEnrollment(issued, canEdit) {
  element('new-enrollment').hidden = !canEdit;
  const states = {pending: 'Aguardando cadastro', used: 'Usado', expired: 'Expirado', revoked: 'Revogado'};
  const table = element('enrollment-rows');
  table.replaceChildren();
  for (const item of issued) {
    const stateTime = item.used || item.revoked;
    const state = states[item.state] + (stateTime ? ' · ' + when(stateTime) : '');
    const row = addRow(table, [item.device, item.site, labels[item.wave], when(item.issued), when(item.expires), state]);
    const actions = row.insertCell();
    if (canEdit && item.state === 'pending') {
      button(actions, 'Revogar código', () => change('revoke-enrollment', item.id, {},
        'Revogar o código de ' + item.device + '?'));
    }
  }
  if (!issued.length) addRow(table, ['Nenhum código emitido']).cells[0].colSpan = 7;
}

function quarantineState(data) {
  if (!data?.enabled) return 'Desativado no equipamento';
  const desired = {available: 'Preparado', pending: 'Isolamento solicitado',
    released: 'Liberação solicitada', expired: 'Prazo encerrado'};
  const last = {active: 'Canal de gestão confirmado', failed: 'Aplicação desfeita',
    released: 'Rede liberada', 'local-release': 'Liberado localmente'};
  return [desired[data.desired], last[data.client_state],
    data.desired === 'pending' && data.expires && 'Até ' + when(data.expires), data.reason].filter(Boolean).join('\n');
}

function openQuarantine(device, expectedId) {
  quarantineDevice = {device, expectedId};
  const form = element('quarantine-form');
  form.reset();
  form.querySelector('.dialog-feedback').textContent = '';
  element('quarantine-device').textContent = device;
  element('quarantine-editor').showModal();
}

function openGrant(device) {
  grantDevice = device;
  const form = element('grant-form');
  form.reset();
  form.querySelector('.dialog-feedback').textContent = '';
  element('grant-device').textContent = device;
  element('grant-editor').showModal();
}

function showGrants(grants, canEdit) {
  const operations = {
    'refresh-apt': 'Atualizar índices APT',
    'refresh-inventory': 'Enviar inventário à organização',
  };
  const states = {pending: 'Disponível', claimed: 'Execução iniciada', revoked: 'Revogada'};
  const table = element('grant-rows');
  table.replaceChildren();
  for (const item of grants) {
    const row = addRow(table, [item.device, item.username + ' · ' + item.uid,
      operations[item.operation], item.reason, item.operator, when(item.expires),
      states[item.state] || labels[item.state]]);
    const actions = row.insertCell();
    if (canEdit && item.state === 'pending') {
      button(actions, 'Revogar autorização', () => change('revoke-temporary-grant', item.id, {},
        'Revogar esta autorização de ' + item.username + ' em ' + item.device + '?'));
    }
  }
}

function showKeyTransition(transition, permitted) {
  keyTransition = transition;
  const open = element('new-key-transition');
  const advance = element('advance-key-transition');
  open.hidden = !permitted || !!(transition && transition.phase !== 'retired');
  advance.hidden = !permitted || !transition || transition.phase === 'retired';
  const table = element('apt-key-groups');
  table.replaceChildren();
  const summary = element('apt-key-summary');
  if (!transition) {
    summary.textContent = 'Nenhuma transição iniciada.';
    return;
  }
  const phases = {pilot: 'Distribuição piloto', general: 'Distribuição geral',
    published: 'Nova publicação confirmada · Retirar chave anterior', retired: 'Transição concluída'};
  const expires = transition.old_days_remaining;
  let expiry = expires === null ? 'Validade da chave anterior não informada.'
    : expires < 0 ? 'A chave anterior venceu.' : 'Chave anterior vence em ' + expires + ' dia(s).';
  if (expires !== null && expires >= 0 && expires <= 14 && transition.phase !== 'retired') expiry = 'Atenção · ' + expiry;
  summary.textContent = phases[transition.phase] + ' · ' + transition.old_key + ' → ' + transition.new_key + ' · ' + expiry;
  const pilot = transition.groups.pilot;
  const groups = Object.values(transition.groups);
  const activeCount = groups.reduce((total, group) => total + group.total, 0);
  const readiness = {pilot: pilot.total > 0 && pilot.total === pilot.new,
    general: groups.every((group) => group.total === group.new),
    published: groups.every((group) => group.total === group.without_old)};
  const captions = {pilot: 'Avançar para distribuição geral', general: 'Registrar publicação com a nova chave',
    published: 'Concluir retirada da chave anterior'};
  advance.textContent = captions[transition.phase] || '';
  advance.disabled = !activeCount || !readiness[transition.phase];
  for (const [wave, group] of Object.entries(transition.groups)) {
    addRow(table, [labels[wave], group.total, group.new, group.without_old, group.missing.join(', ') || '—']);
  }
}

async function issueEnrollment(event) {
  event.preventDefault();
  if (busy) return;
  const form = event.currentTarget;
  const control = form.querySelector('button[type=submit]');
  const feedback = form.querySelector('.dialog-feedback');
  control.disabled = true;
  busy = true;
  feedback.textContent = 'Emitindo códigos…';
  try {
    const {codes, expires} = await api('/v1/admin/action', {action: 'issue-enrollment',
      site: element('enrollment-site').value.trim(), wave: element('enrollment-wave').value,
      hours: Number(element('enrollment-hours').value),
      devices: element('enrollment-devices').value.split('\n').map((name) => name.trim()).filter(Boolean)});
    element('enrollment-editor').close();
    element('enrollment-expiration').textContent = 'Válidos até ' + when(expires);
    element('enrollment-output').value = codes.map(({device, code}) => `${device}\t${code}`).join('\n');
    element('enrollment-secrets').showModal();
    await refresh();
  } catch (error) {
    const output = element('enrollment-editor').open ? feedback : element('message');
    output.textContent = error.message;
  } finally {
    control.disabled = false;
    busy = false;
    updateWindowButtons();
  }
}

function openGroup(group = null) {
  editedGroup = group;
  const criteria = group?.criteria || {};
  element('fleet-editor-title').textContent = group ? 'Editar grupo dinâmico' : 'Novo grupo dinâmico';
  element('fleet-name').value = group?.name || '';
  element('fleet-name').readOnly = !!group;
  for (const key of ['edition', 'release', 'site']) element('fleet-' + key).value = criteria[key] || '';
  element('fleet-labels').value = criteria.labels?.join(', ') || '';
  element('fleet-form').querySelector('.dialog-feedback').textContent = '';
  element('fleet-editor').showModal();
}

function openDeviceMetadata(device) {
  editedDevice = device;
  element('device-metadata-name').textContent = device.name;
  element('device-site').value = device.site || '';
  element('device-labels').value = device.labels.join(', ');
  element('device-metadata-form').querySelector('.dialog-feedback').textContent = '';
  element('device-metadata').showModal();
}

function openIncident(incident) {
  editedIncident = incident;
  element('incident-context').textContent = incident.device + ' · ' + incident.revision;
  element('incident-ticket').value = incident.ticket || '';
  element('incident-form').querySelector('.dialog-feedback').textContent = '';
  element('incident-editor').showModal();
}

function listedLabels(id) {
  return element(id).value.split(',').map((label) => label.trim()).filter(Boolean);
}

async function saveDialog(form, payload) {
  if (busy) return;
  const control = form.querySelector('button[type=submit]');
  const feedback = form.querySelector('.dialog-feedback');
  control.disabled = true;
  feedback.textContent = 'Salvando…';
  busy = true;
  try {
    await api('/v1/admin/action', payload);
    form.closest('dialog').close();
    await refresh();
    element('message').textContent = 'Alteração registrada.';
  } catch (error) {
    const output = form.closest('dialog').open ? feedback : element('message');
    output.textContent = error.message;
  } finally {
    control.disabled = false;
    busy = false;
    updateWindowButtons();
  }
}

const actions = {
  pilot: 'Liberar ao piloto', promote: 'Promover para geral', pause: 'Pausar', resume: 'Retomar',
  retire: 'Retirar revisão', diagnostic: 'Solicitar diagnóstico', 'delete-diagnostic': 'Descartar solicitação',
  'disable-device': 'Desabilitar dispositivo', 'enable-device': 'Habilitar dispositivo',
  'assign-policy': 'Atribuir política', 'clear-policy': 'Retirar atribuição de política',
  'set-window': 'Salvar janela', 'clear-window': 'Remover janela',
  'approve-policy': 'Aprovar política crítica', 'pause-policy': 'Suspender política',
  'resume-policy': 'Retomar política',
};
async function change(action, target, fields = {}, confirmation = undefined) {
  if (busy || !target || !window.confirm(confirmation ?? actions[action] + ' · ' + target + '?')) return;
  const feedback = element(action === 'set-window' || action === 'clear-window' ? 'window-feedback' : 'message');
  if (feedback.id === 'window-feedback') element('message').textContent = '';
  busy = true;
  updateWindowButtons();
  try {
    const payload = {action, target, ...fields};
    if (action === 'assign-policy') payload.profile = element('policies').value;
    const result = await api('/v1/admin/action', payload);
    element('report').hidden = true;
    element('report').textContent = '';
    await refresh();
    feedback.textContent = result.pending_review ?
      'Pedido registrado. A atribuição aguarda aprovação por um operador de auditoria.' :
      'Alteração registrada.';
  } catch (error) { feedback.textContent = error.message; }
  finally {
    busy = false;
    updateWindowButtons();
  }
}

async function simulatePolicy(device) {
  const profile = element('policies').value;
  if (!profile) return;
  try {
    const result = await api('/v1/admin/policy-simulation', {device, profile});
    const preview = element('policy-preview');
    const rules = (items) => items.length ? items.map((rule) =>
      `• ${rule.id} · ${rule.required ? 'Obrigatória' : 'Opcional'} · ${JSON.stringify(rule.value)}`).join('\n') :
      'Nenhuma regra atribuída';
    preview.textContent = [
      result.device + ' · Onda ' + labels[result.wave],
      'Perfil atual · ' + (result.current || 'Nenhum'), rules(result.previous_rules),
      'Perfil proposto · ' + result.proposed, rules(result.proposed_rules),
      result.critical.length ? 'Regras com dupla aprovação · ' + result.critical.join(', ') : '',
      result.exception ? 'Exceção até ' + when(result.exception.expires) + ' · ' + result.exception.reason : '',
      ...result.precedence,
    ].filter(Boolean).join('\n');
    preview.hidden = false;
    preview.focus();
  } catch (error) { element('message').textContent = error.message; }
}

function openPolicyPause(device) {
  pauseTarget = device;
  element('policy-device').textContent = device;
  element('policy-expires').value = '';
  element('policy-reason').value = '';
  element('policy-pause').showModal();
}

function pausePolicy() {
  const expires = element('policy-expires');
  const reason = element('policy-reason');
  if (!expires.reportValidity() || !reason.reportValidity()) return;
  const instant = new Date(expires.value);
  if (!Number.isFinite(instant.getTime())) return;
  element('policy-pause').close();
  return change('pause-policy', pauseTarget, {expires: isoSeconds(instant), reason: reason.value.trim()});
}

async function exportAudit() {
  const start = element('audit-start');
  const end = element('audit-end');
  const feedback = element('audit-feedback');
  const button = element('audit-export');
  if (!start.reportValidity() || !end.reportValidity()) return;
  const first = new Date(start.value);
  const last = new Date(end.value);
  if (!(first < last)) {
    feedback.textContent = 'O fim do intervalo deve ser posterior ao início.';
    return;
  }
  button.disabled = true;
  try {
    const response = await fetch('/v1/admin/audit-export', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({starts_at: isoSeconds(first), ends_at: isoSeconds(last)}),
    });
    if (!response.ok) throw new Error((await response.json()).error);
    const url = URL.createObjectURL(await response.blob());
    const link = document.createElement('a');
    link.href = url;
    link.download = 'linuxbr-auditoria.gpg';
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 30000);
    feedback.textContent = 'Registro assinado pronto para conferência com a chave da organização.';
  } catch (error) { feedback.textContent = error.message; }
  finally { button.disabled = false; }
}

function saveWindow() {
  const revision = selectedRevision();
  if (!canManageWindows || !revision) return;
  const start = element('window-start');
  const end = element('window-end');
  const offset = element('window-offset');
  if (!start.reportValidity() || !end.reportValidity() || !offset.reportValidity()) return;
  const timezone = offset.value.trim();
  if (!/^[+-](?:[01][0-9]|2[0-3]):[0-5][0-9]$/.test(timezone)) {
    element('window-feedback').textContent = 'Informe o fuso no formato +hh:mm ou -hh:mm.';
    offset.focus();
    return;
  }
  const proposed = {starts_at: start.value + timezone, ends_at: end.value + timezone};
  if (!(Date.parse(proposed.ends_at) > Date.parse(proposed.starts_at))) {
    element('window-feedback').textContent = 'O fim da janela precisa ser depois do início.';
    end.focus();
    return;
  }
  const verb = revision.window ? 'Reagendar' : 'Cadastrar';
  return change('set-window', revision.name, {window: proposed, expected_window: revision.window},
    verb + ' janela de ' + revision.name + '?\n\n' + windowRange(proposed));
}

function clearWindow() {
  const revision = selectedRevision();
  if (!canManageWindows || !revision?.window) return;
  return change('clear-window', revision.name, {expected_window: revision.window},
    'Remover a janela de ' + revision.name + '?\n\n' +
    'A revisão poderá voltar a autorizar atualizações fora desse horário se a onda estiver liberada.');
}

async function reload() {
  try {
    await refresh();
    element('message').textContent = 'Painel atualizado.';
  } catch (error) { element('message').textContent = error.message; }
}

element('refresh').addEventListener('click', reload);
element('revision-packages').addEventListener('click', showPackages);
element('new-fleet-group').addEventListener('click', () => openGroup());
element('new-enrollment').addEventListener('click', () => {
  const form = element('enrollment-form');
  form.reset();
  form.querySelector('.dialog-feedback').textContent = '';
  element('enrollment-editor').showModal();
});
element('new-key-transition').addEventListener('click', () => {
  const form = element('apt-key-form');
  form.reset();
  form.querySelector('.dialog-feedback').textContent = '';
  element('apt-key-editor').showModal();
});
element('apt-key-form').addEventListener('submit', (event) => {
  event.preventDefault();
  const expires = element('apt-key-expires').value;
  saveDialog(event.currentTarget, {action: 'open-key-transition',
    old: element('apt-key-old').value.trim(), new: element('apt-key-new').value.trim(),
    old_expires: expires ? isoSeconds(new Date(expires)) : null});
});
element('advance-key-transition').addEventListener('click', () => {
  if (!keyTransition || element('advance-key-transition').disabled) return;
  const signed = keyTransition.phase === 'general';
  change('advance-key-transition', 'apt', {expected_modified: keyTransition.modified, signed_publication_confirmed: signed},
    signed ? 'Você conferiu o InRelease publicado e a assinatura pela nova chave?' : 'Registrar conclusão da etapa atual?');
});
element('enrollment-form').addEventListener('submit', issueEnrollment);
element('grant-form').addEventListener('submit', (event) => {
  event.preventDefault();
  saveDialog(event.currentTarget, {
    action: 'issue-temporary-grant', target: grantDevice, username: element('grant-account').value.trim(),
    uid: Number(element('grant-uid').value), operation: element('grant-operation').value,
    minutes: Number(element('grant-minutes').value), reason: element('grant-reason').value.trim(),
  });
});
element('quarantine-form').addEventListener('submit', (event) => {
  event.preventDefault();
  saveDialog(event.currentTarget, {
    action: 'request-quarantine', target: quarantineDevice.device, expected_id: quarantineDevice.expectedId,
    minutes: Number(element('quarantine-minutes').value), reason: element('quarantine-reason').value.trim(),
  });
});
element('select-enrollment').addEventListener('click', () => {
  element('enrollment-output').focus();
  element('enrollment-output').select();
});
element('enrollment-secrets').addEventListener('close', () => { element('enrollment-output').value = ''; });
for (const control of document.querySelectorAll('[data-close]')) {
  control.addEventListener('click', () => element(control.dataset.close).close());
}
element('fleet-form').addEventListener('submit', (event) => {
  event.preventDefault();
  const criteria = {};
  for (const key of ['edition', 'release', 'site']) {
    const value = element('fleet-' + key).value.trim();
    if (value) criteria[key] = value;
  }
  const tags = listedLabels('fleet-labels');
  if (tags.length) criteria.labels = tags;
  saveDialog(event.currentTarget, {action: 'set-fleet-group', target: element('fleet-name').value.trim(),
    expected_modified: editedGroup?.modified || null, criteria});
});
element('device-metadata-form').addEventListener('submit', (event) => {
  event.preventDefault();
  saveDialog(event.currentTarget, {action: 'set-device-attributes', target: editedDevice.name,
    site: element('device-site').value.trim() || null, labels: listedLabels('device-labels')});
});
element('incident-form').addEventListener('submit', (event) => {
  event.preventDefault();
  saveDialog(event.currentTarget, {action: 'link-incident', target: editedIncident.id,
    ticket: element('incident-ticket').value.trim(), expected_ticket: editedIncident.ticket});
});
element('policy-save').addEventListener('click', pausePolicy);
element('policy-cancel').addEventListener('click', () => element('policy-pause').close());
element('audit-export').addEventListener('click', exportAudit);
element('revisions').addEventListener('change', () => {
  element('window-feedback').textContent = '';
  showWindow();
});
element('set-window').addEventListener('click', saveWindow);
element('clear-window').addEventListener('click', clearWindow);
element('pilot').addEventListener('click', () => change('pilot', element('revisions').value));
for (const action of ['promote', 'pause', 'resume', 'retire']) {
  element(action).addEventListener('click', () => change(action, currentRevision));
}
reload();
