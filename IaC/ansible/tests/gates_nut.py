#!/usr/bin/env python3
"""Confere a ordem do 07-nut-ups.yml: o nut.target só sobe com o upsmon.conf no lugar.

O `nut.target` puxa o `nut-monitor`. Subindo antes do template do
upsmon.conf, o upsmon morria com "Can't open /etc/nut/upsmon.conf", o
systemd estourava o limite de partidas (5 em 1 s) e a task "Habilitar e
iniciar o upsmon" levava "Start request repeated too quickly" (13/10/2026,
primeira execução no nó primário).
"""
import copy
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import jinja2
import yaml

RAIZ = Path(__file__).resolve().parents[1]
play = yaml.safe_load((RAIZ / "playbooks" / "07-nut-ups.yml").read_text(encoding="utf-8"))[0]
falhas = []


def checar(condicao, msg):
    print(f"  {'OK' if condicao else 'FALHOU'} {msg}")
    if not condicao:
        falhas.append(msg)


def achatar(tarefas):
    for t in tarefas or []:
        yield t
        yield from achatar(t.get("block"))


tarefas = list(achatar(play.get("tasks")))
sobe = [i for i, t in enumerate(tarefas)
        if (t.get("ansible.builtin.systemd") or {}).get("name") == "nut.target"
        and (t.get("ansible.builtin.systemd") or {}).get("state") == "started"]
conf = [i for i, t in enumerate(tarefas) if t.get("name", "").startswith("Configurar o upsmon")]
checar(len(sobe) == 1 and len(conf) == 1, "uma task sobe o nut.target e uma grava o upsmon.conf")
checar(bool(sobe and conf) and sobe[0] > conf[0], "nut.target só sobe depois do upsmon.conf gravado")

# Sem diretório explícito, o configure grava nas units um tmpfiles em
# `/nut-common-tmpfiles.conf` (14/10/2026). E o stamp precisa mudar quando
# os argumentos mudam, senão a flag nova nunca chega ao binário.
args = play.get("vars", {}).get("nut_configure_args", [])
checar(any(a.startswith("--with-systemdtmpfilesdir=/") for a in args),
       "configure com --with-systemdtmpfilesdir absoluto")
checar("nut_configure_args" in str(play.get("vars", {}).get("nut_build_id", "")),
       "nut_build_id deriva dos argumentos do configure")
texto = str(tarefas)
checar("nut_configure_args" in texto and "nut_build_id" in texto,
       "configure usa nut_configure_args e o stamp grava nut_build_id")
checar("tmpfiles-nut.conf.j2" not in texto, "sem tmpfiles próprio duplicando o do NUT")

# Desligamento em dois tempos (14/10/2026: bateria de 2 min 31 s, o nó primário morreu
# 13 s depois do LB sem desligar): N s na bateria -> stopall dos convidados;
# LB -> o upsmon desliga o hipervisor; energia de volta -> startall.
TPL = RAIZ / "templates" / "nut"
upsmon = (TPL / "upsmon.conf.j2").read_text(encoding="utf-8")
checar("NOTIFYCMD" in upsmon and "SYSLOG+WALL+EXEC" in upsmon.split("NOTIFYFLAG ONBATT")[1].splitlines()[0]
       and "SYSLOG+WALL+EXEC" in upsmon.split("NOTIFYFLAG ONLINE")[1].splitlines()[0],
       "upsmon manda ONBATT e ONLINE para o upssched (NOTIFYCMD + EXEC)")
sched = (TPL / "upssched.conf.j2").read_text(encoding="utf-8")
checar("AT ONBATT * START-TIMER parar-convidados {{ nut_convidados_parar_apos_s }}" in sched
       and "AT ONLINE * CANCEL-TIMER parar-convidados" in sched
       and "AT ONLINE * EXECUTE religar-convidados" in sched,
       "upssched: timer na bateria, cancelado e religando quando a energia volta")
cmd = (TPL / "upssched-cmd.j2").read_text(encoding="utf-8")
_cmd_codigo = "\n".join(l for l in cmd.splitlines() if not l.lstrip().startswith("#"))
checar("pvesh" not in _cmd_codigo and '$fila/parar' in cmd and '$fila/religar' in cmd,
       "o upssched-cmd (usuário nut) só deixa pedido na fila, não chama o pvesh")
exe = (TPL / "iac-nut-convidados.sh.j2").read_text(encoding="utf-8")
checar("stopall" in exe and "startall" in exe and exe.index('-e "$estado"') < exe.index("startall"),
       "o executor root só religa o que ele mesmo parou (estado)")
tmp = (TPL / "tmpfiles-iac-nut.conf.j2").read_text(encoding="utf-8")
checar("{{ nut_iac_run_dir }} 0750 root nut" in tmp and "{{ nut_iac_run_dir }}/fila 0770 root nut" in tmp,
       "a fila é gravável pelo nut, o diretório do estado não")
caminho = (TPL / "iac-nut-convidados.path.j2").read_text(encoding="utf-8")
checar("PathExistsGlob={{ nut_iac_run_dir }}/fila/*" in caminho, "a .path vigia só a fila")
comum = yaml.safe_load((RAIZ / "inventories/_common/all.yml").read_text(encoding="utf-8"))
checar(comum["nut_iac_estado"].startswith(comum["nut_iac_run_dir"] + "/")
       and "/fila/" not in comum["nut_iac_estado"], "o estado fica fora da fila")
nomes = " ".join(str(t.get("name", "")) + str(t) for t in tarefas)
checar("iac-nut-convidados.path" in nomes and "upssched-cmd.j2" in nomes and "tmpfiles-iac-nut.conf.j2" in nomes,
       "o 07-nut-ups instala fila, upssched, executor e a .path")

# Terraform: ordem e tempo limite de desligamento em todo convidado, com o
# firewall parando por último (ordem 1 = sobe primeiro, desce por último).
tf = (RAIZ.parents[0] / "terraform/proxmox/main.tf").read_text(encoding="utf-8")
recursos = re.split(r'\n(?=resource "proxmox_virtual_environment_(?:vm|container)")', tf)
ordens = {}
for r in recursos[1:]:
    nome = re.match(r'resource "[^"]+" "([^"]+)"', r).group(1)
    m = re.search(r"startup \{\s*order\s*=\s*(\d+)\s*down_delay\s*=\s*(\d+)", r)
    checar(m is not None, f"terraform: {nome} tem startup com order e down_delay")
    if m:
        ordens[nome] = int(m.group(1))
if ordens:
    checar(ordens.get("opnsense") == min(ordens.values()), "terraform: o firewall tem a menor ordem (para por último)")

# ---------------------------------------------------------------------------
# Aviso direto ao ntfy no ONBATT (caminho independente do Alertmanager, que
# poderia demorar mais que os `nut_convidados_parar_apos_s` s até os convidados
# serem parados). Tudo abaixo lê e EXECUTA o alvo real: render dos templates e
# a task do playbook rodada com ansible-playbook, sem cópia da lógica.
print("aviso direto ao ntfy (upssched):")
SINTETICO = {"nut_iac_run_dir": "/run/nut-iac-sintetico", "nut_sysconfdir": "/etc/nut",
             "nut_convidados_parar_apos_s": 60, "fqdn_ntfy": "ntfy.sintetico.example"}


def render(nome, **extra):
    env = jinja2.Environment(loader=jinja2.FileSystemLoader(str(TPL)), undefined=jinja2.StrictUndefined,
                             trim_blocks=True, keep_trailing_newline=True)
    return env.get_template(nome).render(**{**SINTETICO, **extra})


def codigo(texto):
    return "\n".join(l for l in texto.splitlines() if not l.lstrip().startswith("#"))


def ramo(texto, nome):
    """Corpo do `case` de um evento do upssched-cmd, do rótulo até o `;;`."""
    m = re.search(rf"^\s*{re.escape(nome)}\)\n(.*?)^\s*;;", texto, re.S | re.M)
    return m.group(1) if m else ""


sched_r = render("upssched.conf.j2")
checar("AT ONBATT * EXECUTE avisar-ntfy" in codigo(sched_r), "upssched.conf renderizado: AT ONBATT * EXECUTE avisar-ntfy")
checar("AT ONBATT * START-TIMER parar-convidados 60" in codigo(sched_r),
       "upssched.conf renderizado mantém START-TIMER parar-convidados")
cmd_r = render("upssched-cmd.j2")
av = ramo(cmd_r, "avisar-ntfy")
checar(bool(av), "upssched-cmd: ramo avisar-ntfy existe")
checar("curl" in av and "--netrc-file /etc/nut/ntfy.cred" in av, "avisar-ntfy: curl com --netrc-file /etc/nut/ntfy.cred")
checar(re.search(r"--max-time \d+", av) is not None and re.search(r"--connect-timeout \d+", av) is not None,
       "avisar-ntfy: --max-time e --connect-timeout")
checar(re.search(r"(?<![\w-])(--fail|-f)(?![\w-])", av) is not None,
       "avisar-ntfy: curl com --fail (401/403/5xx viram rc 22 e caem no logger)")
checar(re.search(r"(?<![\w-])(-u|--user)(?![\w-])", av) is None, "avisar-ntfy: sem -u/--user (a senha apareceria no ps)")
checar("https://ntfy.sintetico.example/critico" in av and "Priority: 5" in av and "upssched" in av,
       "avisar-ntfy: POST https://<fqdn>/critico, Priority: 5, origem upssched")
checar(re.search(r"&\s*$", av.strip(), re.M) is not None and "</dev/null >/dev/null 2>&1" in av,
       "avisar-ntfy: roda em segundo plano (&) com stdin/stdout/stderr redirecionados")
checar("curl" not in ramo(cmd_r, "parar-convidados") and ': > "$fila/parar"' in ramo(cmd_r, "parar-convidados"),
       "parar-convidados continua gravando a fila sem depender do curl")

cred = [t for t in tarefas if "ntfy.cred" in json.dumps(t, default=str)]
checar(len(cred) == 1, "uma task entrega o /etc/nut/ntfy.cred")
if len(cred) == 1:
    _t = cred[0]
    _a = next((v for k, v in _t.items() if k.endswith(("copy", "template")) and isinstance(v, dict)), {})
    checar(_t.get("no_log") is True, "task da credencial com no_log: true")
    checar(_t.get("diff") is False, "task da credencial com diff: false")
    checar(_a.get("owner") == "nut" and str(_a.get("mode")) == "0400" and _a.get("dest") == "{{ nut_sysconfdir }}/ntfy.cred",
           f"credencial: dest {{{{ nut_sysconfdir }}}}/ntfy.cred, dono nut, modo 0400 ({_a.get('owner')}, {_a.get('mode')})")
_req = []
for _pt in play.get("pre_tasks", []):
    _req += (_pt.get("vars") or {}).get("required_secrets", [])
checar("ntfy_nut_password" in _req, "required_secrets do 07 inclui ntfy_nut_password")
checar(any("curl" in json.dumps(t, default=str) and "assert" in json.dumps(t, default=str)
           for t in list(achatar(play.get("pre_tasks"))) + tarefas),
       "o play confere que o curl existe no nó (assert)")

SENHA_SINTETICA = "senha-sintetica-do-gate-nao-e-real"


def entregar_cred(task, pasta):
    """Roda a task REAL da credencial com ansible-playbook num dest temporário; devolve (bytes, modo, saída)."""
    t = copy.deepcopy(task)
    for k, v in t.items():
        if k.endswith(("copy", "template")) and isinstance(v, dict):
            v["dest"] = str(pasta / "ntfy.cred")
            v.pop("owner", None)  # chown exige root; o dono é afirmado por parse acima
            v.pop("group", None)
    jogo = [{"hosts": "localhost", "gather_facts": False, "connection": "local", "tasks": [t]}]
    (pasta / "jogo.yml").write_text(yaml.safe_dump(jogo), encoding="utf-8")
    (pasta / "vars.json").write_text(json.dumps({"fqdn_ntfy": SINTETICO["fqdn_ntfy"], "ntfy_nut_password": SENHA_SINTETICA,
                                                   "nut_sysconfdir": str(pasta)}), encoding="utf-8")
    env = dict(os.environ, ANSIBLE_LOCALHOST_WARNING="False", ANSIBLE_INVENTORY_UNPARSED_WARNING="False",
               ANSIBLE_CONFIG=str(pasta / "inexistente.cfg"), ANSIBLE_NOCOLOR="1")
    r = subprocess.run(["ansible-playbook", "-i", "localhost,", "-e", f"@{pasta / 'vars.json'}", "--diff", str(pasta / "jogo.yml")],
                       capture_output=True, text=True, cwd=pasta, env=env)
    alvo = pasta / "ntfy.cred"
    saida = r.stdout + r.stderr
    if r.returncode != 0 or not alvo.exists():
        return None, None, saida[-800:]
    return alvo.read_bytes(), stat.S_IMODE(alvo.stat().st_mode), saida


if len(cred) == 1:
    if shutil.which("ansible-playbook") is None:
        if os.environ.get("CI"):
            sys.exit("✗ ansible-playbook ausente no CI — a entrega do ntfy.cred não pode ficar sem execução")
        print("  ! ansible-playbook ausente — entrega do ntfy.cred não executada (localmente; no CI falha)")
    else:
        with tempfile.TemporaryDirectory() as _d:
            _lido, _modo, _saida = entregar_cred(cred[0], Path(_d))
            checar(_lido == f"machine ntfy.sintetico.example login nut password {SENHA_SINTETICA}\n".encode(),
                   "o arquivo entregue está em formato netrc (machine <fqdn> login nut password <valor>)")
            checar(_modo == 0o400, f"modo real do arquivo entregue 0400 ({oct(_modo) if isinstance(_modo, int) else _modo})")
            checar(SENHA_SINTETICA not in _saida, "a senha NÃO aparece na saída do ansible-playbook --diff (no_log e diff: false)")
        with tempfile.TemporaryDirectory() as _d:
            _ruim = copy.deepcopy(cred[0])
            _ruim.pop("no_log", None)
            _ruim.pop("diff", None)
            _, _, _saida = entregar_cred(_ruim, Path(_d))
            checar(SENHA_SINTETICA in _saida, "controle negativo: sem no_log/diff false a senha aparece na saída (a sonda enxerga o vazamento)")


def rodar_cmd(evento, curl_sh):
    """Executa o upssched-cmd REAL (renderizado) com curl e logger falsos no PATH.

    Devolve (rc, segundos, pasta-viva) — o stdout é um pipe lido até o EOF, como o
    upsmon faria: se o curl em segundo plano herdasse o descritor, a leitura
    esperaria o curl e o tempo medido denunciaria."""
    with tempfile.TemporaryDirectory() as d:
        d = Path(d)
        (d / "fila").mkdir()
        (d / "bin").mkdir()
        for nome, corpo in (("curl", curl_sh), ("logger", 'echo "$*" >> "$LOG"\n'), ("hostname", "echo no-sintetico\n")):
            f = d / "bin" / nome
            f.write_text("#!/bin/sh\n" + corpo, encoding="utf-8")
            f.chmod(0o755)
        script = d / "upssched-cmd"
        script.write_text(render("upssched-cmd.j2", nut_iac_run_dir=str(d)).replace(str(d) + "/fila", str(d / "fila")), encoding="utf-8")
        env = dict(os.environ, PATH=f"{d / 'bin'}:/usr/bin:/bin", LOG=str(d / "log"), ARGS=str(d / "args"))
        t0 = time.monotonic()
        try:
            rc = subprocess.run(["/bin/sh", str(script), evento], capture_output=True, text=True, env=env, timeout=20).returncode
        except subprocess.TimeoutExpired:  # ficou preso no curl lento (descritor herdado ou chamada em primeiro plano)
            rc = None
        dt = time.monotonic() - t0
        time.sleep(0.5)  # dá tempo ao segundo plano de gravar o que vai gravar
        sobra = {p.name for p in (d / "fila").iterdir()}
        args = (d / "args").read_text(encoding="utf-8") if (d / "args").exists() else ""
        log = (d / "log").read_text(encoding="utf-8") if (d / "log").exists() else ""
        return rc, dt, sobra, args, log


CURL_LENTO = 'echo "$@" > "$ARGS"\nsleep 30\n'
CURL_QUEBRADO = 'echo "$@" > "$ARGS"\nexit 7\n'
if shutil.which("sh"):
    rc, dt, _, args, _ = rodar_cmd("avisar-ntfy", CURL_LENTO)
    checar(rc == 0 and dt < 5, f"avisar-ntfy volta em {dt:.2f} s com rc 0 mesmo com o curl dormindo 30 s")
    checar("--netrc-file /etc/nut/ntfy.cred" in args and "https://ntfy.sintetico.example/critico" in args and "Priority: 5" in args,
           "o curl falso recebeu --netrc-file, o URL do tópico critico e Priority: 5")
    rc, dt, _, _, log = rodar_cmd("avisar-ntfy", CURL_QUEBRADO)
    checar(rc == 0 and "falha" in log.lower(),
           f"curl falhando (rc 7): rc do script 0 e só uma linha de logger ({log.strip().splitlines()[-1:] })")
    rc, dt, _, _, log = rodar_cmd("avisar-ntfy", 'echo "$@" > "$ARGS"\nexit 22\n')
    checar(rc == 0 and dt < 5 and "curl rc=22" in log,
           f"curl com rc 22 (HTTP 4xx/5xx sob --fail): upssched-cmd rc 0 e logger com o rc ({log.strip().splitlines()[-1:]})")
    rc, dt, fila, _, _ = rodar_cmd("parar-convidados", CURL_QUEBRADO)
    checar(rc == 0 and fila == {"parar"}, f"parar-convidados cria a fila mesmo com o curl quebrado ({sorted(fila)})")
    rc, dt, fila, args, _ = rodar_cmd("parar-convidados", CURL_LENTO)
    checar(rc == 0 and dt < 5 and args == "", "parar-convidados não chama o curl e não espera por ele")
    rc, dt, fila, _, _ = rodar_cmd("religar-convidados", CURL_QUEBRADO)
    checar(rc == 0 and fila == {"religar"}, f"religar-convidados cria a fila ({sorted(fila)})")
    rc, dt, fila, _, log = rodar_cmd("evento-qualquer", CURL_QUEBRADO)
    checar(rc == 0 and fila == set() and "evento desconhecido" in log, "evento desconhecido: só logger, sem fila")

if falhas:
    sys.exit(f"\n✗ gates-nut: {len(falhas)} falha(s)")
print("\n✓ gates-nut")
