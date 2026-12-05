import {chromium} from 'playwright';
import {spawn} from 'node:child_process';
import assert from 'node:assert/strict';
import {mkdir} from 'node:fs/promises';

const port = '8879';
const server = spawn('.venv/bin/python', ['scripts/ui-fixture.py', port], {stdio: 'inherit'});
let browser;
try {
  for (let i = 0; i < 50; i++) {
    try { if ((await fetch(`http://127.0.0.1:${port}/`)).ok) break; } catch {}
    await new Promise(resolve => setTimeout(resolve, 100));
  }
  browser = await chromium.launch({executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE || undefined});
  const page = await browser.newPage();
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  await mkdir('test-results/agents', {recursive: true});

  for (const width of [320, 390, 600, 768, 1024, 1440, 2560]) {
    await page.setViewportSize({width, height: 1000});
    await page.goto(`http://127.0.0.1:${port}/`);
    await page.locator('#view-inicio [data-phone-go="agentes"]').click();
    await page.locator('#view-agentes').getByRole('heading', {name: 'Agentes', exact: true}).waitFor();
    await page.getByRole('button', {name: 'Abrir chat con Tonetti, Disponible · OpenClaw'}).waitFor();
    await page.getByRole('button', {name: 'Abrir chat con Centinela, Disponible · OpenClaw'}).waitFor();
    assert.equal(await page.locator('.process-resident--warning .process-state').textContent(), 'Avisos de tiendas');
    assert.equal(await page.locator('#processHealth').textContent(), '1 con avisos');
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), `Agentes desborda horizontalmente a ${width}px`);
    assert.equal(await page.locator('.phone-nav [aria-current=page]:visible').count(), 1);
    const roomsFit = await page.locator('.agent-room').evaluateAll(rooms => rooms.every(room => {
      const rect = room.getBoundingClientRect();
      return rect.left >= 0 && rect.right <= innerWidth + 1;
    }));
    assert(roomsFit, `Alguna habitación sale del ancho visible a ${width}px`);
    if (width <= 600) {
      assert.equal(await page.locator('#agentCommonRoom:visible').count(), 1);
      assert.equal(await page.locator('#agentOperationsRoom:visible').count(), 1);
      await page.getByRole('button', {name: 'Abrir registros de Price Tracker, Avisos de tiendas'}).waitFor();
      assert.equal(await page.getByRole('tab').count(), 0);
    } else {
      assert.equal(await page.locator('#agentCommonRoom:visible').count(), 1);
      assert.equal(await page.locator('#agentOperationsRoom:visible').count(), 1);
      await page.getByRole('button', {name: 'Abrir registros de Price Tracker, Avisos de tiendas'}).waitFor();
    }
    if ([320, 390, 1440].includes(width)) await page.screenshot({path: `test-results/agents/${width}-rooms.png`, fullPage: true});
  }

  await page.setViewportSize({width: 390, height: 850});
  await page.goto(`http://127.0.0.1:${port}/`);
  await page.locator('#view-inicio [data-phone-go="agentes"]').click();
  await page.getByRole('button', {name: 'Abrir chat con Tonetti, Disponible · OpenClaw'}).click();
  await page.locator('#agentChatDialog').waitFor({state: 'visible'});
  await page.locator('#agentChatInput').fill('Revisa una función pequeña.');
  await page.locator('#agentChatSend').click();
  await page.getByText('La respuesta del agente OpenClaw está lista.', {exact: true}).waitFor();
  assert.equal(await page.locator('#agentChatMessages .agent-message--user').count(), 1);
  assert.match(await page.locator('#agentChatModel').textContent(), /ChatGPT · OpenClaw · conversación en OpenClaw/);
  assert.match(await page.locator('#agentChatMessages').textContent(), /La respuesta del agente OpenClaw está lista\./);
  assert.equal(await page.evaluate(() => localStorage.length), 0, 'El historial del chat no se guarda en localStorage');
  await page.screenshot({path: 'test-results/agents/390-chat.png'});
  await page.locator('[data-close-dialog="agentChatDialog"]').click();
  await page.waitForFunction(() => document.querySelectorAll('#agentChatMessages .agent-message').length === 0);
  assert.equal(await page.locator('#agentChatMessages .agent-message').count(), 0, 'Cerrar el chat vacía la memoria de la interfaz');

  await page.locator('#agentOperationsRoom').waitFor({state: 'visible'});
  await page.getByRole('button', {name: 'Abrir registros de Price Tracker, Avisos de tiendas'}).click();
  await page.getByRole('heading', {name: 'Price Tracker', exact: true}).waitFor();
  await page.getByText('fallos parciales en fuentes; el bot sigue activo', {exact: false}).waitFor();
  assert.equal(await page.locator('#processLogContent img').count(), 0, 'Los registros se insertan como texto, nunca como HTML');
  await page.getByText('[línea con credencial omitida]', {exact: false}).waitFor();
  await page.screenshot({path: 'test-results/agents/390-process-logs.png'});

  await page.locator('[data-close-dialog="processLogDialog"]').click();
  await page.getByRole('button', {name: 'Abrir registros de Centinela, Vigilando'}).click();
  await page.getByRole('heading', {name: 'Centinela', exact: true}).waitFor();
  await page.getByText('Vigilancia iniciada: 5 procesos; 0 requieren revisión.').waitFor();
  await page.locator('[data-close-dialog="processLogDialog"]').click();
  assert.equal(await page.locator('#agentCommonRoom:visible').count(), 1);
  await page.locator('#agentAddOpen').click();
  await page.locator('#agentAddName').fill('Revisor');
  await page.getByRole('button', {name: 'Añadir a la sala'}).click();
  await page.getByRole('button', {name: 'Abrir chat con Revisor, Disponible · OpenClaw'}).waitFor();
  assert.equal(await page.locator('#agentChatDialog').count(), 1);
  assert.deepEqual(errors, []);
  console.log('Agents browser checks: rooms fit at mobile widths, OpenClaw-backed chat, process logs, OpenClaw agent creation; no JavaScript exceptions.');
} finally {
  if (browser) await browser.close();
  server.kill();
}
