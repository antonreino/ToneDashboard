# Agentes y OpenClaw

ToneDashboard usa OpenClaw como runtime único para Tonetti, Centinela y los agentes añadidos desde la interfaz. La cuenta de ChatGPT se autentica en OpenClaw mediante su flujo de inicio de sesión. El Dashboard no contiene credenciales del proveedor ni llama a una API de modelos locales.

## Componentes

- **Gateway:** LaunchAgent `ai.openclaw.gateway`, loopback `127.0.0.1:18789`, autenticación por token privado y API compatible de chat habilitada.
- **Tonetti (`main`):** perfil OpenClaw con herramientas de lectura y edición limitadas a `/Volumes/Datos/Proyectos/ToneDashboard`. No tiene shell, red, mensajería, gestión del Gateway ni procesos.
- **Centinela (`centinela`):** recibe solo el contexto de diagnóstico saneado y no tiene herramientas para modificar el sistema.
- **Centinela reparación (`centinela-repair`):** perfil interno no visible en la sala. Puede editar únicamente una copia aislada de scripts permitidos dentro de `~/Library/Application Support/ToneDashboard/openclaw-agents/centinela`; el servidor valida el diff, ejecuta pruebas predefinidas, aplica una copia aprobada, reinicia el servicio permitido y verifica su estado.
- **Agentes nuevos:** reciben un workspace privado propio y solo herramientas de archivos limitadas a ese directorio.

El API token autoriza el puente del servidor; se lee directamente de `~/.openclaw/openclaw.json`, no se escribe en `.env`, no se entrega al navegador y no se registra. Mantén el Gateway en loopback. No publiques su puerto ni copies el token a incidencias.

## Instalación y comprobación

La instalación inicial requiere OpenClaw para macOS y una sesión de ChatGPT autorizada. En Terminal:

```sh
openclaw models status
openclaw gateway install
openclaw gateway status --deep
curl -fsS http://127.0.0.1:18789/healthz
```

El instalador del proyecto vuelve a asegurar el LaunchAgent del Gateway y retira el servicio heredado `com.tone.opencode-agent`. No instala ni arranca runtimes o modelos locales. El Gateway se inicia con la sesión del usuario, y el Dashboard y los agentes operativos conservan sus propios LaunchAgents.

En macOS, si el workspace de Tonetti está en `/Volumes/Datos`, concede al proceso OpenClaw acceso a **Volúmenes extraíbles** en Privacidad y seguridad. La solicitud de macOS se confirma en el propio equipo; no introduzcas la contraseña en el Dashboard ni la compartas por chat. Comprueba luego el acceso desde la sala de Agentes. Centinela reparación escribe en su workspace dentro del directorio de soporte de la aplicación, en el disco de inicio.

## Integración del Dashboard

El puente `server/openclaw_bridge.py` exige una configuración autenticada en loopback y nunca incluye bodies de error, tokens ni contenido de archivos en errores mostrados. `server/agents.py` lee el catálogo desde OpenClaw, crea agentes con workspaces privados y ejecuta chat asíncrono. El proceso de API mantiene solo el estado efímero necesario para consultar el resultado de una petición; las conversaciones no se escriben en la SQLite del Dashboard.

Para el estado operativo consulta:

```sh
openclaw gateway status --deep
curl -fsS http://127.0.0.1:18789/healthz
launchctl print gui/$(id -u)/ai.openclaw.gateway
```

Si la autenticación de ChatGPT caduca, renueva la sesión con el flujo de OpenClaw (`openclaw models auth login --provider openai`) y comprueba el estado antes de reiniciar el Gateway. No sustituyas OAuth por una clave de API salvo que el propietario lo decida.

Las pruebas automáticas de `server/tests/test_agents.py` comprueban el aislamiento del Gateway, el catálogo, validación de sesiones y el comportamiento del puente sin usar credenciales reales. `server/tests/test_supervisor_agent.py` comprueba la lista permitida, el staging aislado, las pruebas y rollback.
