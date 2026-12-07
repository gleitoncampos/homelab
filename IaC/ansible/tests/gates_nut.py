#!/usr/bin/env python3
"""Confere a ordem do 07-nut-ups.yml: o nut.target só sobe com o upsmon.conf no lugar.

O `nut.target` puxa o `nut-monitor`. Subindo antes do template do
upsmon.conf, o upsmon morria com "Can't open /etc/nut/upsmon.conf", o
systemd estourava o limite de partidas (5 em 1 s) e a task "Habilitar e
iniciar o upsmon" levava "Start request repeated too quickly" (13/10/2026,
primeira execução no nó primário).
"""
import ast
import copy
import importlib.util
import json
import os
import re
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from unittest import mock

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

# Desligamento por carga (02/12/2026, no lugar do timer de 60 s do upssched, que
# parou os convidados de um nó numa queda de 2 min): o vigia para os convidados e
# desliga o host no limite de carga do nó; LB -> o upsmon desliga o hipervisor;
# energia de volta -> startall (e Wake-on-LAN do nó que ficou desligado).
TPL = RAIZ / "templates" / "nut"
upsmon = (TPL / "upsmon.conf.j2").read_text(encoding="utf-8")
checar("NOTIFYCMD" in upsmon and "SYSLOG+WALL+EXEC" in upsmon.split("NOTIFYFLAG ONBATT")[1].splitlines()[0]
       and "SYSLOG+WALL+EXEC" in upsmon.split("NOTIFYFLAG ONLINE")[1].splitlines()[0],
       "upsmon manda ONBATT e ONLINE para o upssched (NOTIFYCMD + EXEC)")
sched = (TPL / "upssched.conf.j2").read_text(encoding="utf-8")
_sched_codigo = "\n".join(l for l in sched.splitlines() if not l.lstrip().startswith(("#", "{#")))
checar("AT ONBATT * EXECUTE avisar-ntfy" in _sched_codigo
       and "AT ONLINE * EXECUTE religar-convidados" in _sched_codigo,
       "upssched: avisa o ntfy na bateria e religa os convidados quando a energia volta")
checar("TIMER" not in _sched_codigo,
       "upssched: sem START-TIMER/CANCEL-TIMER (o timer de 60 s saiu, quem decide é o vigia)")
cmd = (TPL / "upssched-cmd.j2").read_text(encoding="utf-8")
_cmd_codigo = "\n".join(l for l in cmd.splitlines() if not l.lstrip().startswith("#"))
checar("pvesh" not in _cmd_codigo and '$fila/religar' in cmd and "parar-convidados" not in _cmd_codigo,
       "o upssched-cmd (usuário nut) só deixa pedido na fila, não chama o pvesh nem para convidados")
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
checar(not any("parar_apos_s" in p.read_text(encoding="utf-8") for p in TPL.iterdir())
       and not any("parar_apos_s" in k for k in comum),
       "a variável do timer de 60 s (*_parar_apos_s) não existe mais, nem em template nem no all.yml")
checar(comum.get("nut_parar_carga_pct") == {} and comum.get("nut_wol_alvos") == []
       and comum.get("nut_vigia_dry_run") is False,
       "all.yml leva só os defaults vazios do vigia (os valores reais ficam no 95-nut.local.yml, fora do git)")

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
# Aviso direto ao ntfy no ONBATT (caminho independente do Alertmanager).
# Tudo abaixo lê e EXECUTA o alvo real: render dos templates e
# a task do playbook rodada com ansible-playbook, sem cópia da lógica.
print("aviso direto ao ntfy (upssched):")
SINTETICO = {"nut_iac_run_dir": "/run/nut-iac-sintetico", "nut_sysconfdir": "/etc/nut",
             "fqdn_ntfy": "ntfy.sintetico.example", "nut_wol_alvos_no": []}
# Valores de documentação (RFC 5737, faixa de MAC da IANA) no fixture: o hook de
# segredos isenta MAC só em arquivo de fixture listado um por um.
ALVO = yaml.safe_load((Path(__file__).parent / "fixtures" / "nut.yml").read_text(encoding="utf-8"))["alvo"]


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
checar("TIMER" not in codigo(sched_r), "upssched.conf renderizado: sem START-TIMER nem CANCEL-TIMER")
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
checar(ramo(cmd_r, "parar-convidados") == "",
       "upssched-cmd: o ramo parar-convidados saiu (a parada é do vigia)")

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
    rc, dt, fila, _, log = rodar_cmd("parar-convidados", CURL_QUEBRADO)
    checar(rc == 0 and fila == set() and "evento desconhecido" in log,
           f"parar-convidados não é mais evento do upssched: só logger, sem fila ({sorted(fila)})")
    rc, dt, fila, _, _ = rodar_cmd("religar-convidados", CURL_QUEBRADO)
    checar(rc == 0 and fila == {"religar"}, f"religar-convidados cria a fila ({sorted(fila)})")
    rc, dt, fila, args, _ = rodar_cmd("acordar-alvos", CURL_LENTO)
    checar(rc == 0 and fila == {"wol"} and args == "", f"acordar-alvos cria o pedido wol na fila e não chama o curl ({sorted(fila)})")
    rc, dt, fila, _, log = rodar_cmd("evento-qualquer", CURL_QUEBRADO)
    checar(rc == 0 and fila == set() and "evento desconhecido" in log, "evento desconhecido: só logger, sem fila")

# ---------------------------------------------------------------------------
# Vigia de carga: roda o script REAL (renderizado) com upsc, logger, systemctl,
# timeout, shutdown e sleep falsos na frente do PATH — nada aqui toca o NUT nem
# desliga a máquina. A decisão (`decidir`) é função pura, testada sem laço.
# Limites sintéticos (25 e 55), nunca os do nó real.
print("vigia de carga do nobreak:")
VIGIA = {"inventory_hostname": "no-sintetico", "nut_parar_carga_pct": {"no-sintetico": 25},
         "nut_vigia_dry_run": False, "nut_ups_name": "nobreak", "nut_is_primary": True,
         "nut_primary_address": "192.0.2.10", "nut_prefix": "/usr/local",
         "nut_iac_estado": "/run/nut-iac-sintetico/convidados-parados"}


def vigia_texto(**extra):
    return render("iac-nut-vigia.sh.j2", **{**VIGIA, **extra})


def decidir(status, carga, limite):
    """Chama a função `decidir` do script real, carregando só as funções (sem laço, sem NUT)."""
    with tempfile.TemporaryDirectory() as d:
        f = Path(d) / "vigia.sh"
        f.write_text(vigia_texto(), encoding="utf-8")
        r = subprocess.run(["/bin/sh", "-c", '. "$0"; decidir "$1" "$2" "$3"', str(f), status, str(carga), str(limite)],
                           capture_output=True, text=True, env=dict(os.environ, IAC_NUT_VIGIA_LIB="1"), timeout=20)
    return r.stdout.strip()


# O `timeout` falso só registra a chamada (com os argumentos) e devolve RC_TIMEOUT:
# o gate confere que o vigia espera a parada (sem --no-block) e por no máximo 180 s.
FAKES = {"logger": 'echo "$*" >> "$LOG"\n',
         "systemctl": 'echo "systemctl $*" >> "$CHAMADAS"\n',
         "timeout": 'echo "timeout $*" >> "$CHAMADAS"\nexit "${RC_TIMEOUT:-0}"\n',
         "shutdown": 'echo "shutdown $*" >> "$CHAMADAS"\nexit "${RC_SHUTDOWN:-0}"\n',
         "sleep": "exit 0\n"}
# Uma leitura por chamada, na ordem do arquivo $SEQ ("STATUS|CARGA" ou FALHA); a última se repete.
UPSC_FALSO = ('n=$(cat "$SEQ.n" 2>/dev/null || echo 0); n=$((n+1)); echo "$n" > "$SEQ.n"\n'
              'linha=$(sed -n "${n}p" "$SEQ"); [ -n "$linha" ] || linha=$(tail -n 1 "$SEQ")\n'
              '[ "$linha" = FALHA ] && exit 1\n'
              'printf "battery.charge.low: 10\\nups.status: %s\\nbattery.charge: %s\\n" "${linha%%|*}" "${linha#*|}"\n')


def rodar_vigia(leituras, ciclos, rc_timeout=0, rc_shutdown=0, **extra):
    """Roda o vigia por `ciclos` voltas; devolve (rc, log, chamadas, fila, trava)."""
    with tempfile.TemporaryDirectory() as d:
        d = Path(d)
        for sub in ("bin", "prefix/bin", "run/fila"):
            (d / sub).mkdir(parents=True)
        for nome, corpo in FAKES.items():
            (d / "bin" / nome).write_text("#!/bin/sh\n" + corpo, encoding="utf-8")
            (d / "bin" / nome).chmod(0o755)
        (d / "prefix/bin/upsc").write_text("#!/bin/sh\n" + UPSC_FALSO, encoding="utf-8")
        (d / "prefix/bin/upsc").chmod(0o755)
        (d / "seq").write_text("\n".join(leituras) + "\n", encoding="utf-8")
        script = d / "vigia.sh"
        script.write_text(vigia_texto(nut_prefix=str(d / "prefix"), nut_iac_run_dir=str(d / "run"), **extra), encoding="utf-8")
        env = dict(os.environ, PATH=f"{d / 'bin'}:/usr/bin:/bin", LOG=str(d / "log"), CHAMADAS=str(d / "chamadas"),
                   SEQ=str(d / "seq"), IAC_NUT_VIGIA_CICLOS=str(ciclos),
                   RC_TIMEOUT=str(rc_timeout), RC_SHUTDOWN=str(rc_shutdown))
        rc = subprocess.run(["/bin/sh", str(script)], capture_output=True, text=True, env=env, timeout=20).returncode
        lido = lambda n: (d / n).read_text(encoding="utf-8").splitlines() if (d / n).exists() else []
        return rc, lido("log"), lido("chamadas"), {p.name for p in (d / "run/fila").iterdir()}, (d / "run/vigia-disparou").exists()


def desligamentos(chamadas):
    return sum(1 for c in chamadas if c.startswith("shutdown"))


STOPALL = "timeout 180 systemctl start iac-nut-convidados.service"

if shutil.which("sh"):
    TABELA = [("OL", 20, 25, "ficar"), ("OL CHRG", 10, 25, "ficar"), ("OB DISCHRG", 26, 25, "ficar"),
              ("OB DISCHRG", 25, 25, "parar"), ("OB DISCHRG", 54, 55, "parar"), ("OB DISCHRG", 56, 55, "ficar"),
              ("OB DISCHRG LB", 5, 25, "parar"), ("", 25, 25, "invalido"), ("FSD", 10, 25, "invalido"),
              ("OB", "", 25, "invalido"), ("OB", "abc", 25, "invalido"), ("OB", 20, "", "invalido")]
    for st, ch, lim, esperado in TABELA:
        obtido = decidir(st, ch, lim)
        checar(obtido == esperado, f"decidir('{st}', {ch!r}, {lim!r}) = {esperado} (obtido {obtido})")

    rc, log, ch, fila, trava = rodar_vigia(["OL CHRG|20"], 3)
    checar(rc == 0 and desligamentos(ch) == 0 and not fila and not trava, "OL com 20% não para nada")
    rc, log, ch, fila, trava = rodar_vigia(["OB DISCHRG|26"], 3)
    checar(rc == 0 and desligamentos(ch) == 0 and not fila and not trava, "OB com 26% e limite 25 não para nada")
    rc, log, ch, fila, trava = rodar_vigia(["OB DISCHRG|25"], 2)
    checar(desligamentos(ch) == 1 and fila == {"parar"} and trava,
           f"OB com 25% e limite 25 para: pede stopall na fila, grava a trava, desliga ({ch})")
    _ord = [i for i, c in enumerate(ch) if "iac-nut-convidados.service" in c or c.startswith("shutdown")]
    checar(len(_ord) == 2 and "iac-nut-convidados.service" in ch[_ord[0]] and ch[_ord[1]].startswith("shutdown"),
           "o stopall (iac-nut-convidados.service) vem antes do shutdown")
    checar(ch[_ord[0]] == STOPALL and not any("--no-block" in c for c in ch),
           f"o vigia ESPERA o stopall terminar (systemctl start sem --no-block) e por no máximo 180 s ({ch[_ord[0]]})")
    rc, log, ch, fila, trava = rodar_vigia(["OB DISCHRG|54"], 2, nut_parar_carga_pct={"no-sintetico": 55})
    checar(desligamentos(ch) == 1, "OB com 54% e limite 55 (o nó de limite maior) para")
    rc, log, ch, fila, trava = rodar_vigia(["OB DISCHRG|54"], 2, nut_parar_carga_pct={"no-sintetico": 25})
    checar(desligamentos(ch) == 0, "OB com 54% e limite 25 (o nó de limite menor) não para: o limite é o do nó")
    rc, log, ch, fila, trava = rodar_vigia(["OB DISCHRG|40", "OB DISCHRG|25", "OB DISCHRG|22", "OB DISCHRG|20"], 6)
    checar(desligamentos(ch) == 1 and sum("iac-nut-convidados" in c for c in ch) == 1,
           f"dispara uma vez só mesmo com a carga continuando abaixo do limite ({desligamentos(ch)} desligamentos)")
    rc, log, ch, fila, trava = rodar_vigia(["OB DISCHRG|26.0", "OB DISCHRG|24.9"], 3)
    checar(desligamentos(ch) == 1, "carga decimal do upsc (26.0 / 24.9) é lida pela parte inteira")

    # A energia volta DURANTE o stopall: a segunda leitura (depois do stopall) já é OL.
    # O upsmon pode não ter amostrado o OB (piscada < 5 s): sem ONLINE ninguém religaria,
    # então o cancelamento pede o religar na fila, junto do parar que já estava lá.
    rc, log, ch, fila, trava = rodar_vigia(["OB DISCHRG|20", "OL CHRG|50"], 2)
    checar(desligamentos(ch) == 0 and not trava and any("energia voltou" in l for l in log),
           f"energia volta durante o stopall: NÃO desliga, apaga a trava e loga ({desligamentos(ch)} desligamentos, trava={trava})")
    checar(STOPALL in ch and fila == {"parar", "religar"},
           f"energia volta durante o stopall: o cancelamento deixa 'religar' na fila ({sorted(fila)})")
    FILA_DO_CANCELAMENTO = sorted(fila)
    rc, log, ch, fila, trava = rodar_vigia(["OB DISCHRG|20", "OB DISCHRG|19"], 2)
    checar(desligamentos(ch) == 1 and trava and "religar" not in fila and not any("energia voltou" in l for l in log),
           "ainda em bateria depois do stopall: desliga e não pede religar")
    rc, log, ch, fila, trava = rodar_vigia(["OB DISCHRG|20", "FALHA"], 2)
    checar(desligamentos(ch) == 1, "upsc falhando depois do stopall (bateria no limite): desliga, não presume que a energia voltou")
    # Status nem OB nem OL na releitura (vazio, FSD): só OL explícito cancela, o resto desliga.
    for _st in ("", "FSD"):
        rc, log, ch, fila, trava = rodar_vigia(["OB DISCHRG|20", f"{_st}|20"], 2)
        checar(desligamentos(ch) == 1 and "religar" not in fila and not any("energia voltou" in l for l in log),
               f"releitura com status {_st!r} (nem OB nem OL): desliga, não presume que a energia voltou")
    rc, log, ch, fila, trava = rodar_vigia(["OB DISCHRG|20", "OL CHRG|50", "OB DISCHRG|20", "OB DISCHRG|18"], 4)
    checar(desligamentos(ch) == 1 and sum(STOPALL == c for c in ch) == 2,
           "trava apagada com a volta da energia: uma queda nova no mesmo boot dispara de novo")

    # Timeout do stopall: o shutdown sai mesmo assim.
    rc, log, ch, fila, trava = rodar_vigia(["OB DISCHRG|20"], 2, rc_timeout=124)
    checar(desligamentos(ch) == 1 and any("não terminou em 180 s" in l and "rc=124" in l for l in log),
           "stopall estourou os 180 s (rc 124): loga e desliga mesmo assim")

    # Shutdown: o rc é logado; se falhou, a trava é apagada e o laço tenta de novo.
    rc, log, ch, fila, trava = rodar_vigia(["OB DISCHRG|20"], 3, rc_shutdown=1)
    checar(desligamentos(ch) == 3 and not trava and any("rc=1" in l and "shutdown" in l for l in log),
           f"shutdown falhou (rc 1): loga o rc, apaga a trava e tenta de novo a cada ciclo ({desligamentos(ch)} tentativas)")
    rc, log, ch, fila, trava = rodar_vigia(["OB DISCHRG|20"], 3)
    checar(desligamentos(ch) == 1 and trava and any("shutdown -h +0 saiu com rc=0" in l for l in log),
           "shutdown ok: loga rc=0 e a trava continua (dispara uma vez só)")

    rc, log, ch, fila, trava = rodar_vigia(["OB DISCHRG|20", "OB DISCHRG|20", "OL CHRG|50", "OB DISCHRG|20"], 5,
                                           nut_vigia_dry_run=True)
    checar(desligamentos(ch) == 0 and not ch and not fila and not trava,
           "dry-run: não chama systemctl nem shutdown, não grava fila nem trava")
    checar(sum("dry-run: pararia" in l for l in log) == 2,
           f"dry-run: loga 'pararia' uma vez por episódio de bateria ({sum('dry-run: pararia' in l for l in log)} vezes)")

    rc, log, ch, fila, trava = rodar_vigia(["FALHA", "FALHA", "|", "OB DISCHRG|abc", "OB DISCHRG|"], 5)
    checar(rc == 0 and desligamentos(ch) == 0 and not fila, "upsc falhando ou leitura inválida nunca dispara e não derruba o laço")
    checar(sum("falhou" in l for l in log) == 1 and sum("leitura inválida" in l for l in log) == 3,
           f"o erro de leitura é logado só quando muda ({len(log)} linhas)")
    rc, log, ch, fila, trava = rodar_vigia(["FALHA", "OB DISCHRG|20"], 3)
    checar(desligamentos(ch) == 1, "depois de uma leitura que falhou, o vigia volta a decidir")
    # A prova do passo 6 no journal: "leitura ok" na primeira leitura e na volta de um erro.
    rc, log, ch, fila, trava = rodar_vigia(["FALHA", "OL CHRG|50", "OL CHRG|50", "FALHA", "OL CHRG|50"], 5)
    checar(sum("leitura ok" in l for l in log) == 2 and sum("falhou" in l for l in log) == 2,
           f"journal: 'leitura ok' na primeira leitura boa e na volta de cada erro, erro logado ao mudar ({log})")

    for _ruim in ("", 0, 100, "abc"):
        rc, log, ch, fila, trava = rodar_vigia(["OB DISCHRG|1"], 2, nut_parar_carga_pct={"no-sintetico": _ruim})
        checar(rc == 2 and not ch and not trava, f"limite {_ruim!r} no script: sai com 2 sem tocar em nada (rc={rc})")

try:
    render("iac-nut-vigia.sh.j2", **{**VIGIA, "nut_parar_carga_pct": {}})
    _sem_limite = None
except jinja2.exceptions.UndefinedError as e:
    _sem_limite = str(e)
checar(_sem_limite is not None and "no-sintetico" in _sem_limite,
       "sem limite para o nó o template do vigia NÃO renderiza (nunca assume valor)")
checar("default(" not in (TPL / "iac-nut-vigia.sh.j2").read_text(encoding="utf-8"),
       "o template do vigia não tem `default(` para o limite")

_sec = vigia_texto(nut_is_primary=False)
_pri = vigia_texto()
checar('ups="nobreak@192.0.2.10"' in _sec and 'upsc="/usr/bin/upsc"' in _sec,
       "nó secundário lê o nobreak no primário, com o upsc do pacote Debian")
checar('ups="nobreak@localhost"' in _pri and 'upsc="/usr/local/bin/upsc"' in _pri,
       "nó primário lê o nobreak em localhost, com o upsc compilado")
checar('dry_run="sim"' in vigia_texto(nut_vigia_dry_run=True) and 'dry_run="nao"' in _pri,
       "nut_vigia_dry_run entra no script como sim/nao")
checar(_pri.index(': > "$trava"') < _pri.index(': > "$fila/parar"') < _pri.index("shutdown -h +0"),
       "a trava é gravada antes de agir, e a fila de parada antes do shutdown")

unit = render("iac-nut-vigia.service.j2")
checar("Restart=always" in unit and "ExecStart=/usr/local/sbin/iac-nut-vigia" in unit and "\nUser=" not in unit
       and "WantedBy=multi-user.target" in unit,
       "unit do vigia: root, Restart=always, ExecStart do script, sobe no boot")
checar("RestartPreventExitStatus=2" in unit, "unit do vigia: limite inválido (exit 2) não reinicia em laço")


def _tarefa(prefixo, lista=tarefas):
    return next((t for t in lista if str(t.get("name", "")).startswith(prefixo)), None)


_t_script = _tarefa("Instalar o vigia de carga")
_t_unit = _tarefa("Instalar a unit do vigia de carga")
_t_srv = _tarefa("Habilitar e iniciar o vigia de carga")
_h = _tarefa("Reiniciar o vigia de carga", play.get("handlers"))
checar(bool(_t_script and _t_unit and _t_srv and _h), "o 07 instala o script e a unit do vigia, habilita o serviço e tem o handler")
if _t_script and _t_unit and _t_srv and _h:
    _ts = _t_script["ansible.builtin.template"]
    checar(_ts["dest"] == "/usr/local/sbin/iac-nut-vigia" and str(_ts["mode"]) == "0755" and _ts["owner"] == "root",
           "script do vigia: /usr/local/sbin/iac-nut-vigia, root, 0755")
    checar(_t_script.get("notify") == _t_unit.get("notify") == _h["name"],
           "mudou o script ou a unit (limite, dry-run): o handler reinicia o vigia")
    _sd = _t_srv["ansible.builtin.systemd"]
    checar(_sd["name"] == "iac-nut-vigia.service" and _sd["enabled"] is True and _sd["state"] == "started",
           "o vigia fica habilitado no boot e iniciado")

_pre = list(achatar(play.get("pre_tasks")))
_t_lim = _tarefa("Exigir o limite de carga", _pre)
checar(_t_lim is not None, "o 07 tem o assert do limite de carga do nó nos pre_tasks")


def rodar_task(task, variaveis, pasta):
    """Roda UMA task do playbook com ansible-playbook em localhost; devolve (rc, saída)."""
    jogo = [{"hosts": "localhost", "gather_facts": False, "connection": "local", "tasks": [copy.deepcopy(task)]}]
    (pasta / "jogo.yml").write_text(yaml.safe_dump(jogo), encoding="utf-8")
    (pasta / "vars.json").write_text(json.dumps(variaveis), encoding="utf-8")
    env = dict(os.environ, ANSIBLE_LOCALHOST_WARNING="False", ANSIBLE_INVENTORY_UNPARSED_WARNING="False",
               ANSIBLE_CONFIG=str(pasta / "inexistente.cfg"), ANSIBLE_NOCOLOR="1")
    r = subprocess.run(["ansible-playbook", "-i", "localhost,", "-e", f"@{pasta / 'vars.json'}", str(pasta / "jogo.yml")],
                       capture_output=True, text=True, cwd=pasta, env=env)
    return r.returncode, r.stdout + r.stderr


def exigir_ansible(o_que):
    if shutil.which("ansible-playbook") is not None:
        return True
    if os.environ.get("CI"):
        sys.exit(f"✗ ansible-playbook ausente no CI — {o_que} não pode ficar sem execução")
    print(f"  ! ansible-playbook ausente — {o_que} não executado (localmente; no CI falha)")
    return False


if _t_lim is not None and exigir_ansible("o assert do limite"):
    # `inventory_hostname` de `-i localhost,` é "localhost".
    for rotulo, variaveis, deve_passar in (
            ("limite do nó presente", {"nut_parar_carga_pct": {"localhost": 25}, "nut_vigia_dry_run": False}, True),
            ("limite no limite inferior (1)", {"nut_parar_carga_pct": {"localhost": 1}, "nut_vigia_dry_run": True}, True),
            ("dicionário vazio (default do all.yml)", {"nut_parar_carga_pct": {}, "nut_vigia_dry_run": False}, False),
            ("limite só de outro nó", {"nut_parar_carga_pct": {"outro": 25}, "nut_vigia_dry_run": False}, False),
            ("limite 0", {"nut_parar_carga_pct": {"localhost": 0}, "nut_vigia_dry_run": False}, False),
            ("limite 100", {"nut_parar_carga_pct": {"localhost": 100}, "nut_vigia_dry_run": False}, False),
            ("limite texto", {"nut_parar_carga_pct": {"localhost": "25"}, "nut_vigia_dry_run": False}, False),
            ("dry-run texto", {"nut_parar_carga_pct": {"localhost": 25}, "nut_vigia_dry_run": "false"}, False)):
        with tempfile.TemporaryDirectory() as _d:
            _rc, _saida = rodar_task(_t_lim, variaveis, Path(_d))
        if deve_passar:
            checar(_rc == 0, f"assert do limite passa: {rotulo} (rc={_rc})")
        else:
            checar(_rc != 0 and "não tem limite válido" in _saida, f"assert do limite FALHA: {rotulo} (rc={_rc})")

# ---------------------------------------------------------------------------
# Wake-on-LAN do nó que ficou desligado, disparado pelo outro nó, que religa
# primeiro. Script em python3 puro: as funções são testadas sem rede
# (ping, envio e sono injetados), o socket com um gravador, e o script inteiro
# roda com `ping` falso no PATH. Nada aqui chama `principal` com alvo real.
print("Wake-on-LAN dos alvos (iac-nut-wol):")


def carregar_wol(pasta, alvos=None):
    f = Path(pasta) / "iac_nut_wol.py"
    f.write_text(render("iac-nut-wol.py.j2", nut_wol_alvos_no=[ALVO] if alvos is None else alvos), encoding="utf-8")
    spec = importlib.util.spec_from_file_location("iac_nut_wol", f)
    modulo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modulo)
    return modulo, f


def simular(modulo, respostas, alvo=ALVO):
    """Roda `acordar` com ping/envio/sono falsos; `respostas` é uma resposta por ping (a última se repete)."""
    pings, envios, sonos = [], [], []
    it = iter(respostas)

    def responde(ip):
        pings.append(ip)
        return next(it, respostas[-1])

    rc = modulo.acordar(alvo, responde=responde, enviar=lambda mac, bc: envios.append((mac, bc)), dormir=sonos.append)
    return rc, pings, envios, sonos


with tempfile.TemporaryDirectory() as _d:
    wol, _wol_arquivo = carregar_wol(_d)
    _esperado = b"\xff" * 6 + bytes.fromhex(ALVO["mac"].replace(":", "")) * 16
    checar(wol.pacote_magico(ALVO["mac"]) == _esperado and len(_esperado) == 102,
           "pacote mágico: 6 x 0xFF + MAC x 16 (102 bytes)")
    try:
        wol.pacote_magico("zz" + ALVO["mac"][2:])
        _mac_ruim = False
    except ValueError:
        _mac_ruim = True
    checar(_mac_ruim, "MAC malformado é recusado em vez de enviar lixo")

    # O socket: broadcast habilitado ANTES do envio, para (broadcast, 9), sem fixar interface (DECISÃO 030, item 4).
    class SocketGravador:
        eventos = []

        def __init__(self, *a, **k):
            SocketGravador.eventos = [("novo", a)]

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def setsockopt(self, *a):
            SocketGravador.eventos.append(("setsockopt", a))

        def bind(self, *a):
            SocketGravador.eventos.append(("bind", a))

        def sendto(self, dado, endereco):
            SocketGravador.eventos.append(("sendto", (dado, endereco)))

    with mock.patch.object(wol.socket, "socket", SocketGravador):
        wol.enviar(ALVO["mac"], ALVO["broadcast"])
    _ev = [e[0] for e in SocketGravador.eventos]
    _opts = [e[1] for e in SocketGravador.eventos if e[0] == "setsockopt"]
    checar((socket.SOL_SOCKET, socket.SO_BROADCAST, 1) in _opts and _ev.index("setsockopt") < _ev.index("sendto"),
           "envio: SO_BROADCAST ligado antes do sendto")
    checar(("sendto", (_esperado, (ALVO["broadcast"], 9))) in SocketGravador.eventos,
           "envio: pacote mágico para (broadcast do alvo, porta 9)")
    checar("bind" not in _ev and not any(o[1] == getattr(socket, "SO_BINDTODEVICE", -1) for o in _opts),
           "envio: não fixa interface (sem bind nem SO_BINDTODEVICE)")
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as _rx:
        _rx.bind(("127.0.0.1", 0))
        _rx.settimeout(3)
        wol.enviar(ALVO["mac"], "127.0.0.1", _rx.getsockname()[1])
        checar(_rx.recv(512) == _esperado, "envio real por loopback: o pacote chega íntegro")

    _T, _I = ALVO["tentativas"], ALVO["intervalo_s"]
    # Alvo de pé o tempo todo: acompanha a janela inteira (1 ping por rodada + a checagem final) e não manda nada.
    rc, pings, envios, sonos = simular(wol, [True])
    checar(rc == 0 and not envios and sonos == [_I] * _T and len(pings) == _T + 1,
           f"alvo que já responde: acompanha a janela, sai com 0, sem enviar pacote ({len(pings)} pings, {len(sonos)} esperas)")
    rc, pings, envios, sonos = simular(wol, [False, True])
    checar(rc == 0 and not envios and len(pings) == 2 + _T,
           f"o ping de cada rodada para ao primeiro que responde ({len(pings)} pings)")
    # Alvo mudo: 3 pings e um pacote por rodada, mais a checagem final de 3 pings.
    rc, pings, envios, sonos = simular(wol, [False])
    checar(rc == 3 and len(envios) == _T and sonos == [_I] * _T and len(pings) == 3 * _T + 3,
           f"alvo mudo: {_T} pacotes com intervalo de {_I} s, sai com 3 ({len(pings)} pings, {len(envios)} pacotes)")
    checar(all(e == (ALVO["mac"], ALVO["broadcast"]) for e in envios), "cada pacote leva o MAC e o broadcast do alvo")
    rc, pings, envios, sonos = simular(wol, [False] * 7 + [True])
    checar(rc == 0 and len(envios) == 2 and len(pings) == 8,
           f"o alvo responde depois do 2º pacote: para ali, sem mandar o 3º ({len(envios)} pacotes, {len(pings)} pings)")
    # O alvo que ainda está desligando: responde nas primeiras rodadas e depois cai.
    rc, pings, envios, sonos = simular(wol, [True, True, False])
    checar(rc == 3 and len(envios) == 2 and len(pings) == 2 + 3 * 2 + 3,
           f"responde nas 2 primeiras rodadas e depois para: o pacote sai quando deixa de responder ({len(envios)} pacotes, {len(pings)} pings)")
    rc, pings, envios, sonos = simular(wol, [True, True, False, False, False, True])
    checar(rc == 0 and len(envios) == 1 and len(pings) == 6,
           f"alvo ainda desligando: o pacote sai quando para de responder e o script para quando ele acorda ({len(envios)} pacote, {len(pings)} pings)")
    checar(wol.valido(ALVO) and not wol.valido({k: v for k, v in ALVO.items() if k != "mac"})
           and not wol.valido({**ALVO, "tentativas": 0}) and not wol.valido({**ALVO, "intervalo_s": True})
           and not wol.valido({**ALVO, "mac": "zz"}) and not wol.valido({**ALVO, "ip": ""}),
           "alvo válido passa; sem chave, MAC ruim, tentativas 0 ou intervalo booleano não")
with tempfile.TemporaryDirectory() as _d:
    wol_vazio, _ = carregar_wol(_d, alvos=[])
    checar(wol_vazio.principal() == 2, "sem alvo (ou mal formado) o script sai com 2 sem enviar nada")


def rodar_wol(tentativas, ping_ok_a_partir, ping_ok_ate=0):
    """Roda o script inteiro (processo) com `ping` falso: responde da chamada N em diante (0 = nunca),
    e só até a chamada `ping_ok_ate` se ela for > 0."""
    with tempfile.TemporaryDirectory() as d:
        d = Path(d)
        (d / "bin").mkdir()
        (d / "bin" / "ping").write_text(
            '#!/bin/sh\nn=$(cat "$CONT" 2>/dev/null || echo 0); n=$((n+1)); echo "$n" > "$CONT"\n'
            '[ "$OK" -gt 0 ] && [ "$n" -ge "$OK" ] && { [ "$ATE" -eq 0 ] || [ "$n" -le "$ATE" ]; } && exit 0\nexit 1\n',
            encoding="utf-8")
        (d / "bin" / "ping").chmod(0o755)
        alvo = {**ALVO, "ip": "127.0.0.1", "broadcast": "127.0.0.1", "tentativas": tentativas, "intervalo_s": 1}
        _, script = carregar_wol(d, alvos=[alvo])
        env = dict(os.environ, PATH=f"{d / 'bin'}:/usr/bin:/bin", CONT=str(d / "cont"),
                   OK=str(ping_ok_a_partir), ATE=str(ping_ok_ate))
        r = subprocess.run([sys.executable, str(script)], capture_output=True, text=True, env=env, timeout=60)
        chamadas = int((d / "cont").read_text()) if (d / "cont").exists() else 0
        return r.returncode, r.stdout.count("pacote mágico"), chamadas


if shutil.which("sh"):
    _rc, _env, _ch = rodar_wol(3, 8)
    checar((_rc, _env, _ch) == (0, 2, 8), f"script inteiro: ping falso responde na 8ª chamada -> sai com 0 após 2 pacotes ({_rc}, {_env}, {_ch})")
    _rc, _env, _ch = rodar_wol(2, 0)
    checar((_rc, _env, _ch) == (3, 2, 9), f"script inteiro: ping falso mudo -> sai com 3 após 2 pacotes e 9 pings ({_rc}, {_env}, {_ch})")
    _rc, _env, _ch = rodar_wol(3, 1, 2)
    checar((_rc, _env, _ch) == (3, 1, 8),
           f"script inteiro: responde 2 rodadas e depois cai -> 1 pacote, sai com 3 ({_rc}, {_env}, {_ch})")

_unit_wol = render("iac-nut-wol.service.j2")
# A linha exata: o comentário da unit também cita "Type=exec" e não conta.
checar(re.search(r"^Type=exec$", _unit_wol, re.M) is not None and not re.search(r"^Type=(?!exec$)", _unit_wol, re.M)
       and "ExecStart=/usr/local/sbin/iac-nut-wol" in _unit_wol
       and "WantedBy=multi-user.target" in _unit_wol and "After=network-online.target" in _unit_wol,
       "unit do WoL: linha Type=exec (não segura o multi-user.target), depois da rede, sobe no boot do nó")

# O gatilho do ONLINE: o upssched só pede o WoL nos nós com alvo, e o executor root o atende.
_sched_com = render("upssched.conf.j2", nut_wol_alvos_no=[ALVO])
checar("AT ONLINE * EXECUTE acordar-alvos" in codigo(_sched_com) and "acordar-alvos" not in codigo(sched_r),
       "upssched: pede o WoL no ONLINE só nos nós que têm alvo")


def rodar_executor(pedidos, com_estado=False):
    """Roda o iac-nut-convidados REAL com pvesh/systemctl/logger falsos; devolve (chamadas, fila restante)."""
    with tempfile.TemporaryDirectory() as d:
        d = Path(d)
        (d / "bin").mkdir()
        (d / "run/fila").mkdir(parents=True)
        for nome, corpo in (("logger", "exit 0\n"), ("hostname", "echo no-sintetico\n"),
                            ("pvesh", 'echo "pvesh $*" >> "$CHAMADAS"\n'), ("systemctl", 'echo "systemctl $*" >> "$CHAMADAS"\n')):
            (d / "bin" / nome).write_text("#!/bin/sh\n" + corpo, encoding="utf-8")
            (d / "bin" / nome).chmod(0o755)
        for p in pedidos:
            (d / "run/fila" / p).touch()
        estado = d / "run/convidados-parados"
        if com_estado:
            estado.touch()
        script = d / "executor.sh"
        script.write_text(render("iac-nut-convidados.sh.j2", nut_iac_run_dir=str(d / "run"), nut_iac_estado=str(estado)), encoding="utf-8")
        env = dict(os.environ, PATH=f"{d / 'bin'}:/usr/bin:/bin", CHAMADAS=str(d / "chamadas"))
        subprocess.run(["/bin/sh", str(script)], capture_output=True, text=True, env=env, timeout=20)
        lido = (d / "chamadas").read_text(encoding="utf-8").splitlines() if (d / "chamadas").exists() else []
        return lido, {p.name for p in (d / "run/fila").iterdir()}


if shutil.which("sh"):
    _ch, _fila = rodar_executor(["wol"])
    checar(_ch == ["systemctl start --no-block iac-nut-wol.service"] and not _fila,
           f"executor: o pedido wol inicia o iac-nut-wol.service sem esperar e sai da fila ({_ch})")
    _ch, _fila = rodar_executor(["parar"])
    checar(_ch == ["pvesh create /nodes/no-sintetico/stopall"] and not _fila,
           f"executor: o pedido parar (do vigia) faz o stopall e sai da fila ({_ch})")
    _ch, _fila = rodar_executor(["religar"], com_estado=True)
    checar(_ch == ["pvesh create /nodes/no-sintetico/startall"] and not _fila,
           f"executor: o pedido religar faz o startall quando o estado existe ({_ch})")
    _ch, _fila = rodar_executor(["religar"])
    checar(_ch == [] and not _fila,
           f"executor: religar sem estado (a parada não foi dele) não faz nada ({_ch})")
    _ch, _fila = rodar_executor(["parar", "religar"])
    checar(_ch == ["pvesh create /nodes/no-sintetico/stopall", "pvesh create /nodes/no-sintetico/startall"] and not _fila,
           f"executor: parar grava o estado, então o religar seguinte faz o startall ({_ch})")
    # Resultado final do cancelamento do vigia: a fila que ele deixa, atendida pelo executor, para e religa.
    _ch, _fila = rodar_executor(FILA_DO_CANCELAMENTO)
    checar(_ch == ["pvesh create /nodes/no-sintetico/stopall", "pvesh create /nodes/no-sintetico/startall"] and not _fila,
           f"cancelamento do vigia ({FILA_DO_CANCELAMENTO}) atendido pelo executor: convidados parados e religados ({_ch})")

_t_wol = _tarefa("Instalar o Wake-on-LAN")
_t_wol_en = _tarefa("Habilitar o Wake-on-LAN")
checar(bool(_t_wol and _t_wol_en), "o 07 instala o script e a unit do WoL e habilita a unit")
if _t_wol and _t_wol_en:
    _itens = {i["src"]: i for i in _t_wol["loop"]}
    checar(_itens["iac-nut-wol.py.j2"]["dest"] == "/usr/local/sbin/iac-nut-wol" and str(_itens["iac-nut-wol.py.j2"]["mode"]) == "0750"
           and _t_wol["ansible.builtin.template"]["owner"] == "root",
           "script do WoL: /usr/local/sbin/iac-nut-wol, root, 0750 (leva MAC e IP do alvo)")
    _sd = _t_wol_en["ansible.builtin.systemd"]
    checar(_sd["name"] == "iac-nut-wol.service" and _sd["enabled"] is True and "state" not in _sd,
           "a unit do WoL só é habilitada: iniciar no apply mandaria pacote a cada execução")
    checar(_t_wol["when"] == _t_wol_en["when"] == "nut_wol_alvos_no | length > 0",
           "o WoL só é instalado no nó que tem alvo")

_t_set = next((t for t in _pre if "nut_wol_alvos_no" in (t.get("ansible.builtin.set_fact") or {})), None)
checar(_t_set is not None, "o 07 define nut_wol_alvos_no nos pre_tasks")
if _t_set is not None:
    def _alvos_do_no(host, alvos):
        _expr = _t_set["ansible.builtin.set_fact"]["nut_wol_alvos_no"]
        _txt = jinja2.Environment().from_string(_expr).render(nut_wol_alvos=alvos, inventory_hostname=host)
        return ast.literal_eval(_txt)
    checar(_alvos_do_no("outro-no", [ALVO]) == [ALVO], "o nó que NÃO é o alvo acorda o alvo")
    checar(_alvos_do_no(ALVO["nome"], [ALVO]) == [], "o próprio alvo não acorda a si mesmo")
    checar(_alvos_do_no("outro-no", []) == [], "sem alvo no inventário, ninguém acorda ninguém")

_t_alvo = _tarefa("Exigir alvos de Wake-on-LAN", _pre)
checar(_t_alvo is not None, "o 07 tem o assert dos alvos de Wake-on-LAN nos pre_tasks")
if _t_alvo is not None and exigir_ansible("o assert dos alvos de WoL"):
    for rotulo, alvos, deve_passar in (
            ("um alvo completo", [ALVO], True),
            ("lista vazia (default do all.yml)", [], True),
            ("sem mac", [{k: v for k, v in ALVO.items() if k != "mac"}], False),
            ("mac malformado", [{**ALVO, "mac": ALVO["mac"][:-3]}], False),
            ("sem broadcast", [{k: v for k, v in ALVO.items() if k != "broadcast"}], False),
            ("tentativas 0", [{**ALVO, "tentativas": 0}], False),
            ("tentativas texto", [{**ALVO, "tentativas": "4"}], False),
            ("intervalo 0", [{**ALVO, "intervalo_s": 0}], False)):
        with tempfile.TemporaryDirectory() as _d:
            _rc, _saida = rodar_task(_t_alvo, {"nut_wol_alvos": alvos}, Path(_d))
        if deve_passar:
            checar(_rc == 0, f"assert dos alvos de WoL passa: {rotulo} (rc={_rc})")
        else:
            checar(_rc != 0 and "mal formado" in _saida, f"assert dos alvos de WoL FALHA: {rotulo} (rc={_rc})")

if falhas:
    sys.exit(f"\n✗ gates-nut: {len(falhas)} falha(s)")
print("\n✓ gates-nut")
