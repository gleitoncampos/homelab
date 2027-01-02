#!/usr/bin/env python3
"""Gate do Syncthing do cofre (docker/_catalog/syncthing-darkhold/swarm/).

Trava o que, se mudar, quebra em silêncio:
- tag fixa, sem root, raiz read_only e `cap_drop: [ALL]`;
- a GUI sem porta publicada, só pelo Traefik atrás de `rede-admin@file`;
- só a porta do protocolo, em modo host, fora das 22000/22001 das outras
  instâncias (docker/_catalog/syncthing/) e com a interna igual à publicada:
  o Syncthing anuncia a porta em que escuta;
- banco e chaves no disco local do node01, o share só como pasta sincronizada;
- o .stignore deixa de fora o que não pode ir ao PC: originais (/Brutos), a
  trava e os lotes do gravador da agenda e a lixeira do Samba (/.recycle);
- o 04 só faz o deploy no nó e com o share que o 12 monta (cifs), grava o
  .stignore na raiz do share, e configura opções, pasta, PC e GUI pela API de
  dentro do contêiner, com os segredos do vault pelo stdin ou pelo env da
  stack, nunca no argv (nem no do curl: a chave vai por arquivo de
  cabeçalho), e no_log;
- as opções escutam na porta que o compose publica, sem descoberta local
  (não atravessa o Swarm) nem NAT;
- a pasta tem versões por 30 dias (staggered, maxAge) e varredura periódica
  sem watcher (inotify não funciona em share de rede);
- só a parte do Syncthing do cofre tem a tag `syncthing-darkhold`.
Os asserts do 04 são avaliados com o Jinja, como o Ansible avalia `that`.
"""
import re
import sys
from pathlib import Path

import yaml
from jinja2 import Environment, StrictUndefined

RAIZ = Path(__file__).resolve().parents[1]
REPO = RAIZ.parents[1]
DIR = "docker/_catalog/syncthing-darkhold/swarm"
falhas = []


def checar(condicao, msg):
    print(f"  {'OK' if condicao else 'FALHOU'} {msg}")
    if not condicao:
        falhas.append(msg)


def ler(caminho, rel):
    checar(caminho.is_file(), f"existe {rel}")
    return caminho.read_text(encoding="utf-8") if caminho.is_file() else ""


def modulo(t, nome):
    return t.get(f"ansible.builtin.{nome}", t.get(nome))


ja = Environment(undefined=StrictUndefined)


def avalia(expr, **v):
    return ja.compile_expression(str(expr).strip().removeprefix("{{").removesuffix("}}"))(**v)


# --- compose ---
texto = ler(REPO / DIR / "compose.yml", f"{DIR}/compose.yml")
compose = yaml.safe_load(texto) if texto else {}
svcs = compose.get("services") or {}
checar(set(svcs) == {"syncthing-darkhold"}, f"um serviço, syncthing-darkhold (achado: {sorted(svcs)})")
s = svcs.get("syncthing-darkhold") or {}
dep = s.get("deploy") or {}
lim = (dep.get("resources") or {}).get("limits") or {}

checar(re.fullmatch(r"syncthing/syncthing:\d+\.\d+(\.\d+)?", str(s.get("image"))) is not None,
       f"imagem syncthing/syncthing com tag de versão (achado: {s.get('image')})")
checar(str(s.get("user")) == "1000:1000", "user 1000:1000 (dono do share no mount)")
checar(s.get("read_only") is True and s.get("cap_drop") == ["ALL"], "read_only e cap_drop [ALL]")
checar(dep.get("mode") == "replicated" and dep.get("replicas") == 1, "uma réplica")
checar([str(c) for c in (dep.get("placement") or {}).get("constraints") or []] == ["node.hostname == docker-swarm-node01"],
       "constraint no node01 (o único com o share darkhold)")
checar(bool(lim.get("cpus")) and bool(lim.get("memory")) and bool(lim.get("pids")), "limits cpus, memory e pids")
checar("/rest/noauth/health" in str((s.get("healthcheck") or {}).get("test")), "healthcheck em /rest/noauth/health")
checar(not s.get("labels"), "label só em deploy.labels")
checar(s.get("networks") == ["traefik_public"] and ((compose.get("networks") or {}).get("traefik_public") or {}).get("external") is True,
       "só traefik_public, externa")

portas = sorted((p.get("published"), p.get("target"), p.get("protocol"), p.get("mode"))
                for p in s.get("ports") or [] if isinstance(p, dict))
ESP_P = sorted([(22002, 22002, "tcp", "host"), (22002, 22002, "udp", "host")])
checar(portas == ESP_P and len(portas) == len(s.get("ports") or []),
       f"portas: só o protocolo, interna igual à publicada, modo host, sem a GUI nem descoberta local (achado: {portas})")

vols = [v for v in s.get("volumes") or [] if isinstance(v, str)]
checar(sorted(vols) == sorted(["/srv/containers/syncthing-darkhold/config:/var/syncthing/config",
                               "/mnt/darkhold:/var/syncthing/darkhold"]),
       f"config local em /srv/containers, share como pasta (achado: {vols})")
tmp = [v for v in s.get("volumes") or [] if isinstance(v, dict)]
checar(tmp == [{"type": "tmpfs", "target": "/tmp"}], "tmpfs em /tmp (raiz read_only)")

env = {k: str(v) for k, v in (s.get("environment") or {}).items()}
checar(env == {"STGUIAPIKEY": "${STGUIAPIKEY}", "STNODEFAULTFOLDER": "true"},
       f"environment: chave da API do 04 e sem pasta padrão (achado: {sorted(env)})")

lbs = dict(str(x).split("=", 1) for x in dep.get("labels") or [])
R = "traefik.http.routers.syncthing-darkhold."
ESP_LB = {"traefik.enable": "true", R + "rule": 'Host("${FQDN}")', R + "entrypoints": "websecure",
          R + "tls.certresolver": "cloudflare", R + "middlewares": "rede-admin@file", R + "service": "syncthing-darkhold",
          "traefik.http.services.syncthing-darkhold.loadbalancer.server.port": "8384"}
checar(lbs == ESP_LB, f"labels do Traefik (sobra/diverge: {sorted(set(lbs.items()) ^ set(ESP_LB.items()))})")
checar(":-" not in texto and ":?" not in texto, "nenhum `${VAR:-padrão}`")

# --- .stignore ---
ign = [x.strip() for x in ler(REPO / DIR / "stignore", f"{DIR}/stignore").splitlines()]
regras = {x for x in ign if x and not x.startswith("//")}
for r in ("/Brutos", "/_scripts", "/.scf/trava", "/.scf/trava.orfa-*", "/.scf/lotes", "/.scf/antes", ".*.scf-tmp", "/.recycle"):
    checar(r in regras, f"stignore ignora {r}")
checar(not any(x.startswith("!") for x in regras), "stignore sem exceção (!)")

# --- playbook 04 ---
play = (yaml.safe_load(ler(RAIZ / "playbooks/04-stack-management.yml", "playbooks/04-stack-management.yml")) or [{}])[0]
pv = play.get("vars") or {}
pre = play.get("pre_tasks") or []
t04 = play.get("tasks") or []
NOS = "{{ _st_darkhold_nos | first }}"

prox = yaml.safe_load(ler(RAIZ / "inventories/prod/group_vars/proxmox/10-defaults.yml",
                          "inventories/prod/group_vars/proxmox/10-defaults.yml")) or {}
ct = next((c for c in prox.get("nas_docs_cts") or [] for x in c.get("shares") or [] if x.get("share") == "darkhold"), {})
sh = next((x for x in ct.get("shares") or [] if x.get("share") == "darkhold"), {})
mnt, local = pv.get("syncthing_darkhold_mountpoint"), pv.get("syncthing_darkhold_dir")
checar(pv.get("syncthing_darkhold_no") == ct.get("hostname") and mnt == sh.get("destino") and sh.get("ro") is False,
       "04: nó e mountpoint = hostname e destino do share darkhold no nas_docs_cts, gravável")
checar(f"node.hostname == {pv.get('syncthing_darkhold_no')}" in [str(c) for c in (dep.get("placement") or {}).get("constraints") or []],
       "04: nó = constraint do compose")
checar(f"{local}/config:/var/syncthing/config" in vols and f"{mnt}:/var/syncthing/darkhold" in vols,
       "04: syncthing_darkhold_dir e mountpoint = binds do compose")

val = next((t for t in pre if "validate_vault.yml" in str(modulo(t, "include_tasks"))), {})
checar({"syncthing_darkhold_api_key", "syncthing_darkhold_gui_password"}
       <= set((val.get("vars") or {}).get("required_secrets") or []), "04: segredos do Syncthing do cofre no required_secrets")

blocos = [t for t in t04 if t.get("tags") == ["syncthing-darkhold"]]
checar(len(blocos) == 1 and isinstance(blocos[0].get("block"), list), "04: um bloco com a tag syncthing-darkhold")
blk = blocos[0].get("block") if blocos else []
fora = [t.get("name") for t in t04 if t not in blocos and "darkhold" in str(t).lower()]
checar(not fora, f"04: nada do Syncthing do cofre fora do bloco tagueado (achado: {fora})")

dep_t = next((t for t in blk if (t.get("vars") or {}).get("stack_name") == "syncthing-darkhold"), {})
inc = modulo(dep_t, "include_tasks") or {}
dv = dep_t.get("vars") or {}
checar(isinstance(inc, dict) and "portainer_stack.yml" in str(inc.get("file"))
       and (inc.get("apply") or {}).get("tags") == ["syncthing-darkhold"] and dep_t.get("no_log") is True,
       "04: deploy pelo portainer_stack.yml, apply tag syncthing-darkhold, no_log")
checar(dv.get("stack_compose_path") == f"{DIR}/compose.yml", "04: stack_compose_path do compose do cofre")
se = {e.get("name"): str(e.get("value")) for e in dv.get("stack_env") or []}
interp = set(re.findall(r"(?<!\$)\$\{([A-Za-z_][A-Za-z0-9_]*)", texto))
checar(se == {"FQDN": "{{ fqdn_syncthing_darkhold }}", "STGUIAPIKEY": "{{ syncthing_darkhold_api_key }}"},
       f"04: stack_env FQDN e chave da API do vault (achado: {sorted(se)})")
checar(set(se) == interp, f"04: stack_env = interpolações do compose ({sorted(set(se) ^ interp)})")
for inv_rel in ("inventories/_common/all.yml", "inventories/prod/group_vars/all/00-common.yml",
                "inventories/dev/group_vars/all/00-common.yml"):
    inv = yaml.safe_load(ler(RAIZ / inv_rel, inv_rel)) or {}
    checar(inv.get("fqdn_syncthing_darkhold") == "syncthing-darkhold.{{ homelab_domain }}", f"{inv_rel}: fqdn_syncthing_darkhold")

antes = blk[:blk.index(dep_t)] if dep_t in blk else []
fm = next((t for t in antes if ((modulo(t, "command") or {}).get("argv") or [None])[0] == "findmnt"), {})
checar((modulo(fm, "command") or {}).get("argv") == ["findmnt", "-rn", "-o", "FSTYPE", "--mountpoint",
                                                     "{{ syncthing_darkhold_mountpoint }}"]
       and fm.get("failed_when") is False and fm.get("delegate_to") == NOS, "04: findmnt do share darkhold no nó, antes do deploy")
reg = fm.get("register") or "_sem_reg"
ast = next((t for t in antes if reg in str((modulo(t, "assert") or {}).get("that"))), {})
that = (modulo(ast, "assert") or {}).get("that") or []


def share_ok(rc, out):
    return bool(that) and all(avalia(c, **{reg: {"rc": rc, "stdout": out}}) for c in that)


checar(share_ok(0, "cifs\n") and share_ok(0, "smb3\n"), "04: aceita share cifs/smb3")
checar(not share_ok(0, "ext4\n") and not share_ok(1, "") and not share_ok(0, ""), "04: recusa fs do host e share ausente")
checar("12-nas-documentos-galeria.yml" in str((modulo(ast, "assert") or {}).get("fail_msg")), "04: mensagem manda rodar o 12")
escritas = [t for t in antes if modulo(t, "file") or modulo(t, "copy")]
checar(len(escritas) == 2 and ast in antes and all(antes.index(ast) < antes.index(t) for t in escritas)
       and all(t.get("delegate_to") == NOS for t in escritas), "04: share conferido antes de escrever qualquer coisa no nó")
cp = next((modulo(t, "copy") for t in escritas if modulo(t, "copy")), {}) or {}
checar(str(cp.get("src", "")).endswith(f"/../../../{DIR}/stignore") and cp.get("dest") == "{{ syncthing_darkhold_mountpoint }}/.stignore",
       "04: .stignore do repositório na raiz do share")
fl = next((modulo(t, "file") for t in escritas if modulo(t, "file")), {}) or {}
checar(fl.get("path") == "{{ syncthing_darkhold_dir }}/config" and str(fl.get("owner")) == "1000" and str(fl.get("mode")) == "0700",
       "04: config local do dono 1000 (user do compose), 0700")

depois = blk[blk.index(dep_t) + 1:] if dep_t in blk else []
esp = next((t for t in depois if "health=healthy" in ((modulo(t, "command") or {}).get("argv") or [])), {})
cfg = next((t for t in depois if "/config/folders/darkhold" in str((modulo(t, "command") or {}).get("argv"))), {})
checar(bool(esp) and bool(esp.get("until")) and esp.get("delegate_to") == NOS
       and "label=com.docker.swarm.service.name=syncthing-darkhold_syncthing-darkhold" in (modulo(esp, "command") or {}).get("argv", []),
       "04: espera o contêiner saudável no nó")
checar(bool(cfg) and bool(esp) and depois.index(esp) < depois.index(cfg), "04: configuração depois do deploy e da espera")
ca = [str(x) for x in (modulo(cfg, "command") or {}).get("argv") or []]
scr = next((x for x in ca if "/config/folders/darkhold" in x), "")
checar(ca[:3] == ["docker", "exec", "-i"] and ca[4:6] == ["sh", "-c"] and "127.0.0.1:8384" in scr
       and cfg.get("delegate_to") == NOS, "04: configuração por docker exec, pela API local do contêiner")
checar("printf 'X-API-Key: %s\\n' \"$STGUIAPIKEY\" > \"$H\"" in scr and '-H @"$H"' in scr
       and "trap 'rm -f \"$H\"' EXIT" in scr and "X-API-Key: $STGUIAPIKEY\"" not in scr,
       "04: chave do env do contêiner por arquivo de cabeçalho, fora do argv do curl")
checar("$B/config/options" in scr and scr.find("envia PATCH \"$opcoes\"") != -1
       and scr.find("antes=$(estado)") < scr.find("envia PATCH \"$opcoes\"") < scr.find("depois=$(estado)")
       and "config/options" in scr[scr.find("estado()"):scr.find("antes=$(estado)")],
       "04: opções aplicadas entre o antes e o depois, e comparadas no estado")
checar(scr.rfind("config/gui") > scr.rfind("config/folders/darkhold") and "antes" in scr and "depois" in scr,
       "04: GUI por último (o PATCH reinicia a GUI); changed pelo antes/depois")
cv = cfg.get("vars") or {}
pasta = cv.get("_st_darkhold_pasta") or {}
checar(pasta.get("id") == "darkhold" and pasta.get("path") == "/var/syncthing/darkhold" and pasta.get("type") == "sendreceive",
       "04: pasta darkhold no bind do share, sendreceive")
checar(pasta.get("versioning") == {"type": "staggered", "params": {"maxAge": "2592000"}}, "04: versões staggered por 30 dias")
checar(pasta.get("fsWatcherEnabled") is False and int(pasta.get("rescanIntervalS") or 0) > 0, "04: sem watcher, varredura periódica")
checar("_st_darkhold_pc" in str(pasta.get("devices")) and str(cv.get("_st_darkhold_pc")) == "{{ syncthing_darkhold_pc_id | default('') }}",
       "04: pasta compartilhada só com o PC do inventário (opcional)")
op = cv.get("_st_darkhold_opcoes") or {}
esc = [("tcp" if p[2] == "tcp" else "quic") + f"://0.0.0.0:{p[1]}" for p in portas]
checar(bool(portas) and op.get("listenAddresses") == esc,
       f"04: escuta na mesma porta que o compose publica, tcp e quic (esperado {esc})")
checar(op.get("localAnnounceEnabled") is False and op.get("globalAnnounceEnabled") is True and op.get("relaysEnabled") is True
       and op.get("natEnabled") is False and op.get("crashReportingEnabled") is False and op.get("urAccepted") == -1,
       "04: sem descoberta local nem NAT; descoberta global e relay ligados; sem relatório de uso")
gui = cv.get("_st_darkhold_gui") or {}
checar(gui == {"user": "{{ syncthing_darkhold_gui_user }}", "password": "{{ syncthing_darkhold_gui_password }}"},
       "04: usuário e senha da GUI do play e do vault")
stdin = str((modulo(cfg, "command") or {}).get("stdin"))
checar(all(v in stdin for v in ("_st_darkhold_gui", "_st_darkhold_dev", "_st_darkhold_pasta", "_st_darkhold_opcoes"))
       and "read -r opcoes" in scr and "to_json" in stdin
       and not any("syncthing_darkhold_gui_password" in x or "syncthing_darkhold_api_key" in x for x in ca)
       and cfg.get("no_log") is True, "04: segredos só pelo stdin, fora do argv, com no_log")
fw = str(cfg.get("failed_when"))
checar("rc != 0" in fw and "'ok'" in fw and "'mudou'" in fw and "'mudou'" in str(cfg.get("changed_when")),
       "04: configuração falha fora de ok/mudou e só muda ao mudar")

if falhas:
    print(f"\n{len(falhas)} FALHOU")
    sys.exit(1)
print("\nsyncthing-darkhold: tudo OK")
