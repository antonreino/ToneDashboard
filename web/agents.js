(() => {
  const root = document.getElementById('view-agentes');
  if (!root || !window.ToneAPI) return;
  const state = {agents: [], processes: [], models: [], conversation: [], agent: null, runId: null, timer: null, busy: false};
  const byId = id => document.getElementById(id);
  const escapeSelector = value => CSS.escape(String(value));

  function make(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  function placeResident(node, index, total, kind, status) {
    const count = Math.max(1, total);
    if (kind === 'agent') {
      const working = status === 'working';
      const spread = count === 1 ? 30 : 18 + (index * 64 / (count - 1));
      const x = working ? 47 + (index % 2) * 12 : spread;
      const y = working ? 78 + (index % 2) * 3 : 80 + (index % 2) * 2;
      node.style.setProperty('--room-x', `${x}%`);
      node.style.setProperty('--room-y', `${y}%`);
      node.style.setProperty('--room-mobile-x', `${count === 1 ? 27 : 17 + (index * 66 / (count - 1))}%`);
      node.style.setProperty('--room-mobile-y', `${working ? 77 : 80}%`);
      node.style.setProperty('--wander-x', `${index % 2 ? -58 : 58}px`);
      node.style.setProperty('--wander-y', `${index % 2 ? -5 : 5}px`);
      node.style.setProperty('--wander-delay', `${-index * 1.7}s`);
      node.style.zIndex = String(10 + Math.round(parseFloat(node.style.getPropertyValue('--room-y')) || 0));
      if (status === 'ready' && index > 0 && index % 3 === 2) node.classList.add('agent-resident--resting');
      return;
    }
    const x = count === 1 ? 50 : 8 + (index * 84 / (count - 1));
    const mobileColumn = index % 3;
    const mobileRow = Math.floor(index / 3);
    const mobileCount = Math.min(3, count - mobileRow * 3);
    const mobileX = mobileCount === 1 ? 50 : 18 + (mobileColumn * 64 / (mobileCount - 1));
    node.style.setProperty('--room-x', `${x}%`);
    node.style.setProperty('--room-y', '81%');
    node.style.setProperty('--room-mobile-x', `${mobileX}%`);
    node.style.setProperty('--room-mobile-y', `${mobileRow ? 91 : 68}%`);
    node.style.setProperty('--wander-x', `${index % 2 ? -14 : 14}px`);
    node.style.setProperty('--wander-delay', `${-index * 1.2}s`);
    node.style.zIndex = String(10 + Math.round(parseFloat(node.style.getPropertyValue('--room-y')) || 0));
  }

  function agentCard(agent, index, total) {
    const button = make('button', `agent-resident agent-resident--${agent.state || 'error'}`);
    button.type = 'button';
    button.dataset.agentId = agent.id;
    button.setAttribute('aria-label', `Abrir chat con ${agent.name}, ${agent.state_label}`);
    placeResident(button, index, total, 'agent', agent.state);
    const sprite = make('span', 'agent-sprite');
    sprite.setAttribute('aria-hidden', 'true');
    const person = make('span', 'agent-sprite__person');
    person.append(make('i', 'agent-sprite__hat'), make('i', 'agent-sprite__head'), make('i', 'agent-sprite__body'), make('i', 'agent-sprite__scarf'), make('i', 'agent-sprite__feet'));
    const desk = make('span', 'agent-sprite__desk');
    desk.append(make('i'), make('b'));
    sprite.append(person, desk);
    const chair = make('span', 'agent-sprite__chair');
    sprite.append(chair);
    const copy = make('span', 'agent-resident__copy');
    copy.append(make('strong', '', agent.name), make('small', '', agent.role));
    const badge = make('span', `agent-state agent-state--${agent.state || 'error'}`);
    badge.append(make('i'), document.createTextNode(agent.state_label || 'Revisar'));
    button.append(sprite, copy, badge);
    button.addEventListener('click', () => openChat(agent));
    return button;
  }

  function processCard(process, index, total) {
    const button = make('button', `process-resident process-resident--${process.state || 'error'}`);
    button.type = 'button';
    button.dataset.processId = process.id;
    button.title = `${process.description || process.name} · Pulsa para ver los registros`;
    button.setAttribute('aria-label', `Abrir registros de ${process.name}, ${process.state_label}`);
    placeResident(button, index, total, 'process', process.state);
    const sprite = make('span', 'process-sprite');
    sprite.setAttribute('aria-hidden', 'true');
    const person = make('span', 'agent-sprite__person');
    person.append(make('i', 'agent-sprite__hat'), make('i', 'agent-sprite__head'), make('i', 'agent-sprite__body'), make('i', 'agent-sprite__scarf'), make('i', 'agent-sprite__feet'));
    const desk = make('span', 'agent-sprite__desk');
    desk.append(make('i'), make('b'));
    const chair = make('span', 'agent-sprite__chair');
    sprite.append(person, desk, chair);
    const emblem = make('span', 'process-emblem', process.id === 'bot-observer' ? '◉' : process.id === 'price-tracker' ? '¤' : process.id === 'emby-organizer' ? '▤' : '✧');
    emblem.setAttribute('aria-hidden', 'true');
    const copy = make('span', 'process-resident__copy');
    copy.append(make('strong', '', process.name));
    const badge = make('span', `process-state process-state--${process.state || 'error'}`);
    badge.append(make('i'), document.createTextNode(process.state_label || 'Revisar'));
    button.append(sprite, emblem, copy, badge);
    button.addEventListener('click', () => showLogs(process));
    return button;
  }

  function render(payload) {
    state.agents = Array.isArray(payload.agents) ? payload.agents : [];
    state.processes = Array.isArray(payload.processes) ? payload.processes : [];
    state.models = Array.isArray(payload.models) ? payload.models : [];
    const agentTarget = byId('agentCards');
    const processTarget = byId('processCards');
    agentTarget.replaceChildren(...(state.agents.length ? state.agents.map((agent, index) => agentCard(agent, index, state.agents.length)) : [make('p', 'room-empty', 'No hay agentes cargados. Comprueba OpenCode y el modelo local.') ]));
    processTarget.replaceChildren(...(state.processes.length ? state.processes.map((process, index) => processCard(process, index, state.processes.length)) : [make('p', 'room-empty', 'No hay procesos configurados.') ]));
    const issues = state.processes.filter(item => item.state === 'error').length;
    const health = byId('processHealth');
    health.classList.toggle('room-health--error', issues > 0);
    health.replaceChildren(make('i'), document.createTextNode(issues ? `${issues} por revisar` : `${state.processes.length} en marcha`));
    const selector = byId('agentAddModel');
    const selected = selector.value;
    selector.replaceChildren(...state.models.map(model => {
      const option = document.createElement('option');
      option.value = model.id;
      option.textContent = model.name;
      return option;
    }));
    if (state.models.some(model => model.id === selected)) selector.value = selected;
    if (!state.models.length) {
      const option = document.createElement('option'); option.value = ''; option.textContent = 'No hay modelos locales disponibles'; selector.append(option);
    }
    byId('agentAddForm').querySelector('button[type="submit"]').disabled = !state.models.length;
  }

  async function refresh() {
    try {
      render(await ToneAPI.json('/api/agents'));
    } catch (error) {
      byId('agentCards').replaceChildren(make('p', 'room-error', `No se pudo consultar OpenCode: ${error.message}`));
      byId('processCards').replaceChildren(make('p', 'room-error', `No se pudieron consultar los procesos: ${error.message}`));
      byId('processHealth').classList.add('room-health--error');
      byId('processHealth').replaceChildren(make('i'), document.createTextNode('Sin conexión'));
    }
  }

  function appendMessage(role, content) {
    const target = byId('agentChatMessages');
    target.querySelector('.agent-chat-empty')?.remove();
    const item = make('article', `agent-message agent-message--${role}`);
    item.append(make('small', '', role === 'user' ? 'Tú' : state.agent?.name || 'Agente'), make('p', '', content));
    target.append(item);
    target.scrollTop = target.scrollHeight;
  }

  function setBusy(busy, label = '') {
    state.busy = busy;
    byId('agentChatSend').disabled = busy;
    byId('agentChatInput').disabled = busy;
    byId('agentChatSend').textContent = busy ? 'Trabajando…' : 'Enviar';
    if (label) byId('agentChatModel').textContent = label;
  }

  function idleLabel() {
    return state.agent ? `${state.agent.model_name} · OpenCode · sesión temporal` : '';
  }

  function openChat(agent) {
    state.agent = agent;
    state.conversation = [];
    state.runId = null;
    state.busy = false;
    if (state.timer) clearTimeout(state.timer);
    byId('agentChatTitle').textContent = agent.name;
    byId('agentChatModel').textContent = `${agent.model_name} · OpenCode · sesión temporal`;
    byId('agentChatMessages').replaceChildren(make('p', 'agent-chat-empty', 'La conversación solo vive mientras esta ventana está abierta.'));
    byId('agentPermission').hidden = true;
    byId('agentChatInput').value = '';
    byId('agentChatSend').disabled = false;
    byId('agentChatInput').disabled = false;
    byId('agentChatSend').textContent = 'Enviar';
    byId('agentChatDialog').showModal();
    byId('agentChatInput').focus();
  }

  async function pollRun() {
    if (!state.runId) return;
    try {
      const result = await ToneAPI.json(`/api/agents/runs/${encodeURIComponent(state.runId)}`);
      if (result.permission) {
        const permission = result.permission;
        byId('agentPermissionText').textContent = `${permission.title}${permission.description ? ` · ${permission.description}` : ''}`;
        byId('agentPermissionCommand').textContent = [permission.command, ...(permission.patterns || [])].filter(Boolean).join('\n');
        byId('agentPermissionApprove').dataset.permissionId = permission.id;
        byId('agentPermissionReject').dataset.permissionId = permission.id;
        byId('agentPermission').hidden = false;
        setBusy(true, 'Esperando tu autorización');
      } else {
        byId('agentPermission').hidden = true;
        setBusy(result.status === 'running' || result.status === 'approval', result.status === 'complete' ? '' : 'Tonetti está trabajando…');
      }
      if (result.status === 'complete') {
        appendMessage('assistant', result.reply || 'Listo.');
        state.conversation.push({role: 'assistant', content: result.reply || 'Listo.'});
        state.runId = null;
        setBusy(false, idleLabel());
        await refresh();
        return;
      }
      if (result.status === 'error') {
        appendMessage('assistant', result.error || 'No se pudo completar la solicitud.');
        state.runId = null;
        setBusy(false, idleLabel());
        await refresh();
        return;
      }
      state.timer = setTimeout(pollRun, 900);
    } catch (error) {
      appendMessage('assistant', `Se perdió la conexión con el agente: ${error.message}`);
      state.runId = null;
      setBusy(false, idleLabel());
    }
  }

  byId('agentChatForm').addEventListener('submit', async event => {
    event.preventDefault();
    if (!state.agent || state.busy) return;
    const input = byId('agentChatInput');
    const message = input.value.trim();
    if (!message) return;
    const history = state.conversation.slice(-12).map(row => ({role: row.role, content: row.content}));
    state.conversation.push({role: 'user', content: message});
    appendMessage('user', message);
    input.value = '';
    setBusy(true, 'Conectando con OpenCode…');
    try {
      const run = await ToneAPI.json(`/api/agents/${encodeURIComponent(state.agent.id)}/chat`, {message, history});
      state.runId = run.run_id;
      byId('agentPermission').hidden = true;
      pollRun();
      refresh();
    } catch (error) {
      appendMessage('assistant', error.message);
      setBusy(false, idleLabel());
    }
  });

  async function decidePermission(decision) {
    const permissionId = byId(decision === 'once' ? 'agentPermissionApprove' : 'agentPermissionReject').dataset.permissionId;
    const currentText = byId('agentPermissionCommand').textContent;
    const permission = await ToneAPI.json(`/api/agents/runs/${encodeURIComponent(state.runId)}/permission`, {permission_id: permissionId, decision});
    if (permission.ok) {
      byId('agentPermission').hidden = true;
      byId('agentPermissionCommand').textContent = '';
      setBusy(true, decision === 'once' ? 'Autorizado una vez; esperando el resultado…' : `Permiso rechazado${currentText ? '' : '.'}`);
      pollRun();
    }
  }
  byId('agentPermissionApprove').addEventListener('click', () => decidePermission('once').catch(error => { byId('agentPermissionText').textContent = error.message; }));
  byId('agentPermissionReject').addEventListener('click', () => decidePermission('reject').catch(error => { byId('agentPermissionText').textContent = error.message; }));

  async function showLogs(process) {
    byId('processLogTitle').textContent = process.name;
    byId('processLogState').textContent = `${process.state_label} · launchd: ${process.service_state}${process.has_recent_error ? ' · se detectaron errores recientes' : ''}`;
    byId('processLogContent').replaceChildren(make('p', 'muted', 'Leyendo registros…'));
    byId('processLogDialog').showModal();
    try {
      const result = await ToneAPI.json(`/api/agents/processes/${encodeURIComponent(process.id)}`);
      const sections = result.logs.map(entry => {
        const section = make('section', 'process-log-section');
        section.append(make('h4', '', entry.label), make('pre', '', entry.text));
        return section;
      });
      byId('processLogContent').replaceChildren(...sections);
    } catch (error) {
      byId('processLogContent').replaceChildren(make('p', 'room-error', error.message));
    }
  }

  byId('agentsRefresh').addEventListener('click', refresh);
  byId('agentAddOpen').addEventListener('click', async () => { await refresh(); byId('agentAddStatus').textContent = ''; byId('agentAddDialog').showModal(); });
  byId('agentAddForm').addEventListener('submit', async event => {
    event.preventDefault();
    const status = byId('agentAddStatus');
    status.textContent = 'Añadiendo…';
    const form = event.currentTarget;
    try {
      await ToneAPI.json('/api/agents', {name: byId('agentAddName').value.trim(), model_id: byId('agentAddModel').value});
      byId('agentAddDialog').close();
      form.reset();
      await refresh();
    } catch (error) { status.textContent = error.message; }
  });
  document.querySelectorAll('[data-close-dialog]').forEach(button => button.addEventListener('click', () => byId(button.dataset.closeDialog).close()));
  byId('agentChatDialog').addEventListener('close', () => {
    if (state.timer) clearTimeout(state.timer);
    state.timer = null;
    state.conversation = [];
    state.agent = null;
    state.runId = null;
    state.busy = false;
    byId('agentChatMessages').replaceChildren(make('p', 'agent-chat-empty', 'La conversación solo vive mientras esta ventana está abierta.'));
    byId('agentPermission').hidden = true;
  });
  document.querySelectorAll('[data-agent-room]').forEach(tab => tab.addEventListener('click', () => {
    document.querySelectorAll('[data-agent-room]').forEach(item => item.setAttribute('aria-selected', String(item === tab)));
    root.dataset.activeRoom = tab.dataset.agentRoom;
    root.scrollIntoView({block: 'start', behavior: 'smooth'});
  }));
  refresh();
  setInterval(() => { if (!document.hidden && root.classList.contains('active')) refresh(); }, 20000);
  window.ToneAgents = Object.freeze({refresh});
})();
