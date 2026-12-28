<div align="center">

<h1><img src="resources/logo.svg" width="456" alt="latch"></h1>

**Dale a tu agente de IA una terminal real.**

latch ejecuta programas interactivos en una terminal que sigue abierta entre comandos.<br>
Tu agente escribe, espera y lee. Vos podés entrar cuando te necesita.

[![CI](https://img.shields.io/github/actions/workflow/status/alejandro-meza/latch/ci.yml?branch=main&style=flat-square&label=CI)](https://github.com/alejandro-meza/latch/actions/workflows/ci.yml)
![Versión 0.7.2](https://img.shields.io/badge/versi%C3%B3n-0.7.2-7c3aed?style=flat-square)
![Plataforma: Linux x86-64](https://img.shields.io/badge/plataforma-linux%20x86--64-7c3aed?style=flat-square&logo=linux&logoColor=white)
![Hecho en Rust](https://img.shields.io/badge/hecho%20en-rust-7c3aed?style=flat-square&logo=rust&logoColor=white)
[![Licencia: MIT](https://img.shields.io/badge/licencia-MIT-7c3aed?style=flat-square)](LICENSE)

[English](README.md) · **Español**

[Instalación](#instalación) ·
[Primeros pasos](#primeros-pasos) ·
[Para vos](#para-vos) ·
[Para tus agentes](#para-tus-agentes) ·
[Documentación](#documentación)

</div>

## Por qué latch

Los agentes que programan, como Claude Code y Codex, suelen ejecutar comandos por tuberías,
no en una terminal. Muchos programas interactivos notan la diferencia: se cuelgan, fallan o
desactivan sus menús. Y aunque arranquen, el agente necesita una forma de volver a ellos
después.

latch abre el programa en una terminal real y lo mantiene corriendo en segundo plano. Cada
paso es entonces un comando común: arrancar, escribir, esperar un patrón, leer.

```mermaid
graph TD
    A["Tu agente de IA"] -->|"run, send,<br/>expect, output"| L["latch"]
    L --> S["Sesión: una terminal real<br/>que sigue abierta"]
    Y["Vos"] -.->|"latch attach<br/>(sesiones tmux)"| S
    S --> P["Programa interactivo"]
```

- **Las sesiones siguen abiertas.** El programa conserva su estado de un comando al otro.
- **Los programas de pantalla completa funcionan.** Los menús con flechas, `vim` y `htop`
  corren en un tmux oculto.
- **Podés intervenir.** Entrá a una sesión tmux para iniciar sesión o responder una
  pregunta, y después dejala corriendo.
- **También sirve para scripts.** `--json` devuelve un objeto por comando, incluso con error.
- **Un solo ejecutable.** El servicio en segundo plano arranca solo cuando hace falta.

## Instalación

latch corre en **Linux x86-64**. Instalalo desde un checkout:

```bash
git clone https://github.com/alejandro-meza/latch
cd latch
./install.sh
latch version
```

Para compilar hacen falta Rust 1.91 o posterior y algunos
[paquetes del sistema](rust/DISTRIBUTION.md#rebuild-and-test). Para usar latch, ninguno.
Instalá también `tmux` si querés programas de pantalla completa, `latch attach` o
`latch view`.

Los comandos van a `~/.local/bin`, que tiene que estar en tu `PATH`. Para otra ubicación,
corré `./install.sh --prefix /ruta/absoluta`. Si ese directorio ya tiene un `latch` que el
instalador no administra, lo deja como está y te avisa.

Después, enseñales a tus agentes cuándo y cómo usar latch:

```bash
latch skill install claude --user    # Claude Code, en todos tus proyectos
latch skill install agents --user    # Codex, Kimi, OpenCode y otros
```

`latch-rs-ctl rollback` vuelve a la compilación anterior y `latch-rs-ctl uninstall`
desinstala latch. La [guía de distribución](rust/DISTRIBUTION.md) cubre paquetes y
actualizaciones.

## Primeros pasos

Con la skill instalada, tu agente corre estos comandos por vos. Para ver cómo funcionan,
abrí una shell y preguntale en qué terminal está:

```bash
# 1. Arrancar un programa interactivo
latch run "sh -i"
#    → Session ID: a3f2b1c4   (abajo usá tu propio ID)

# 2. Escribir un comando y esperar la respuesta
latch send a3f2b1c4 "tty" --enter
latch expect a3f2b1c4 "/dev/pts/[0-9]+" --timeout 5

# 3. Cerrar la sesión
latch kill a3f2b1c4
```

La respuesta es una ruta como `/dev/pts/3`: el programa está en una terminal real. Por una
tubería, `tty` responde `no es un tty`.

Tres cosas para saber:

- **El programa es una sola cadena entre comillas**, como en `latch run "my-cli --verbose"`.
- **Leer consume.** `run`, `expect` y `output` muestran el texto nuevo una sola vez.
- **Un timeout nunca cierra la sesión.** `expect` devuelve 2 y podés volver a esperar.

La [guía de uso](guide/usage.md) (en inglés) explica patrones, secuencias de teclas, códigos
de salida y recuperación.

## Elegir un modo

| Modo | Comando | Para qué |
|---|---|---|
| **PTY** | `latch run` | Programas que trabajan línea por línea: prompts, menús numerados, salida simple |
| **tmux** | `latch run --tmux` | Menús con flechas y programas de pantalla completa, o sesiones a las que quizás quieras entrar |
| **View** | `latch view` | Un programa que querés mirar en tu propio tmux |

PTY no necesita nada más instalado. `send`, `expect`, `output` y `kill` funcionan con los
dos tipos de `run`. Por ejemplo, esto baja una opción en un menú y la elige:

```bash
latch send a3f2b1c4 "\x1b[B\r"
```

## Para vos

### El panel

Corré `latch` sin argumentos en una terminal:

<p align="center">
  <img src="resources/panel-es.png" width="660" alt="El panel de latch: el logo, el estado LISTO con dos sesiones en marcha y un menú con sesiones, skill, servicio en segundo plano, idioma y salir">
</p>

Desde ahí podés entrar a las sesiones que tienen abiertas tus agentes, mirarlas o cerrarlas,
administrar la skill y detener el servicio en segundo plano. El panel está en inglés y en
español: `latch language es` lo cambia.

### Entrar a una sesión

```bash
latch attach a3f2b1c4                # mirar y escribir
latch attach a3f2b1c4 --read-only    # solo mirar
```

Funciona con las sesiones arrancadas con `--tmux`. Presioná
<kbd>Ctrl</kbd>+<kbd>]</kbd> para salir y dejar el programa corriendo. Las demás teclas van
al programa, así que turnate con el agente.

### Mirar un programa

```bash
latch view "docker stats"            # una ventana nueva en tu tmux
latch view "docker stats" --split    # al lado del panel actual
```

`view` necesita una sesión tmux tuya. El panel es tuyo: no es una sesión de latch, y los
agentes no pueden controlarlo a través de latch.

## Para tus agentes

**La skill** viene dentro del ejecutable. Usá `--project` en lugar de `--user` para
instalarla en un solo repositorio. Después de actualizar latch, `latch skill status` te dice
qué copias quedaron viejas.

**La salida JSON** es la forma estable de leer resultados desde un script:

```bash
latch --json run "cat"
```

```json
{"backend":"pty","ok":true,"output":"","session_id":"a3f2b1c4","v":1}
```

El [contrato JSON](rust/README.md#json-contract-v1) lista cada campo y código de error.

**Los namespaces** separan a los agentes que trabajan en paralelo. Cada uno tiene sus propias
sesiones y su propio servicio en segundo plano:

```bash
latch --agent reviewer run "my-cli"
latch --agent reviewer sessions
```

También podés definir `LATCH_AGENT`. Los namespaces evitan accidentes, pero no son una
barrera de seguridad: cualquier proceso del mismo usuario puede elegir cualquier nombre.

**Otras formas de conectar:** los [adaptadores por proyecto](rust/HARNESSES.md) preparan un
repositorio para un agente en particular. El [servidor MCP](rust/MCP.md), opcional, atiende a
agentes sin acceso a una shell y ejecuta solo los programas que vos listás.

## Comandos

| Comando | Para qué |
|---|---|
| `latch` | Abre el panel |
| `latch run "<comando>"` | Arranca una sesión |
| `latch send <id> "<teclas>"` | Escribe en una sesión |
| `latch expect <id> "<regex>"` | Espera un patrón |
| `latch output <id>` | Lee la salida nueva |
| `latch attach <id>` | Abre una sesión tmux en tu terminal |
| `latch kill <id>` | Cierra una sesión |
| `latch sessions` | Lista las sesiones |
| `latch view "<comando>"` | Abre un programa en tu propio tmux |
| `latch skill` | Instala, revisa o quita la skill |
| `latch doctor` | Revisa la instalación sin arrancar nada |
| `latch daemon status` | Muestra el servicio en segundo plano |
| `latch daemon stop` | Lo detiene y cierra **todas** las sesiones del namespace |

`latch <comando> --help` muestra las opciones.

## Documentación

Todos estos documentos están en inglés.

| Documento | Para qué leerlo |
|---|---|
| [Guía de uso](guide/usage.md) | Lectura de la salida, patrones, teclas, códigos de salida y recuperación |
| [Distribución](rust/DISTRIBUTION.md) | Paquetes, actualizaciones, rollback y sistemas Linux probados |
| [Adaptadores por proyecto](rust/HARNESSES.md) | Preparar un repositorio para un agente |
| [Servidor MCP](rust/MCP.md) y [registro](rust/MCP_SETUP.md) | Agentes sin acceso a una shell |
| [Desarrollo](rust/README.md) | Arquitectura, compilación, pruebas y contrato JSON |
| [Comportamiento garantizado](rust/acceptance/README.md) | Lo que promete cada comando, con la prueba que lo comprueba |
| [Contribuir](CONTRIBUTING.md) | Informar problemas y enviar cambios |

## Historia

latch empezó como un programa en Python que nunca se publicó. Desde la 0.4.0 es un único
ejecutable Rust.

## Licencia

[MIT](LICENSE) © Alejandro Meza

<sub>Logo hecho con [logolith](https://github.com/alejandro-meza/logolith). [Cómo lo usa latch](resources/logolith).</sub>
