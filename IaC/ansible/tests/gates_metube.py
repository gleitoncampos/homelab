#!/usr/bin/env python3
"""Gate do MeTube (docker/_catalog/metube/swarm/compose.yml e deploy no 04).

Trava o que, se mudar, quebra em silêncio:
- imagem da fábrica por tag e digest, sem porta publicada, atrás de `rede-admin@file`;
- uma réplica no node02, o único nó com a fila do NAS (mp0 do 11);
- a fila é o mesmo caminho no compose, no 04 e no group_vars/proxmox;
- read_only e cap_drop testados com a imagem (o security_opt o stack deploy descarta);
- ytdl-options entregue por `configs:` no caminho do YTDL_OPTIONS_FILE, sem cookie;
- presets por `configs:` no YTDL_OPTIONS_PRESETS_FILE: só o hotmart, só Referer e Origin;
- o 04 confere o fstype da fila (cifs/smb3) e cria o estado 1001:100 antes do deploy.
Os asserts do 04 são avaliados com o Jinja, como o Ansible avalia `that`.
"""
import json
import re
import sys
from pathlib import Path

import yaml
from jinja2 import Environment, StrictUndefined

RAIZ = Path(__file__).resolve().parents[1]
REPO = RAIZ.parents[1]
DIR = "docker/_catalog/metube/swarm"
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
ja.filters["extract"] = lambda k, d: d[k]


def avalia(expr, **v):
    return ja.compile_expression(str(expr).strip().removeprefix("{{").removesuffix("}}"))(**v)


# --- compose ---
texto = ler(REPO / DIR / "compose.yml", f"{DIR}/compose.yml")
compose = yaml.safe_load(texto) if texto else {}
svcs = compose.get("services") or {}
checar(set(svcs) == {"metube"}, f"serviço único metube (achado: {sorted(svcs)})")
s = svcs.get("metube") or {}
dep = s.get("deploy") or {}

# Digest inteiro não vai literal (o pre-commit barra hex de 64): forma completa + 12 primeiros.
REF, DIG = "ghcr.io/gleitoncampos/metube:2026.12.24-r9", "6fb66213ea67"
img = str(s.get("image"))
checar(re.fullmatch(re.escape(f"{REF}@sha256:{DIG}") + "[0-9a-f]{52}", img) is not None,
       f"imagem {REF}@sha256:{DIG}… (achado: {img})")
checar("ports" not in s, "sem ports: (entra só pelo Traefik)")
checar(dep.get("mode") == "replicated" and dep.get("replicas") == 1, "uma réplica")
checar((dep.get("restart_policy") or {}).get("condition") == "on-failure", "restart_policy on-failure")
lim = (dep.get("resources") or {}).get("limits") or {}
checar(bool(lim.get("cpus")) and bool(lim.get("memory")) and bool(lim.get("pids")), f"limits cpus, memory e pids (achado: {lim})")
checar(s.get("read_only") is True and s.get("cap_drop") == ["ALL"], "read_only e cap_drop [ALL]")
checar("security_opt" not in s and "user" not in s, "sem security_opt (descartado no stack deploy) e sem user (1001:100 da imagem)")
checar("/tmp" in [str(v.get("target")) for v in s.get("volumes") or [] if isinstance(v, dict) and v.get("type") == "tmpfs"],
       "tmpfs em /tmp (o entrypoint grava o log do POT server lá)")
checar(s.get("networks") == ["traefik_public"] and ((compose.get("networks") or {}).get("traefik_public") or {}).get("external") is True,
       "rede traefik_public externa")
checar(s.get("healthcheck", {}).get("test", [None])[:2] == ["CMD", "curl"] and "8081" in str(s.get("healthcheck")),
       "healthcheck por curl na 8081")

# Traefik: label só em deploy.labels, router metube atrás de rede-admin@file.
checar(not s.get("labels"), "label só em deploy.labels (o provider swarm não lê o do container)")
lbs = dict(str(x).split("=", 1) for x in dep.get("labels") or [])
R = "traefik.http.routers.metube."
ESP_LB = {"traefik.enable": "true", R + "rule": 'Host("${FQDN}")', R + "entrypoints": "websecure",
          R + "tls.certresolver": "cloudflare", R + "middlewares": "rede-admin@file", R + "service": "metube",
          "traefik.http.services.metube.loadbalancer.server.port": "8081"}
checar(lbs == ESP_LB, f"labels do Traefik (sobra/diverge: {sorted(set(lbs.items()) ^ set(ESP_LB.items()))})")

# Ambiente: exato. Interpolação só das duas do 04, sem padrão.
ESP_ENV = {"DOWNLOAD_DIR": "/downloads", "STATE_DIR": "/state", "TEMP_DIR": "/downloads/.tmp",
           "MAX_CONCURRENT_DOWNLOADS": "1", "YTDL_OPTIONS_FILE": "/config/ytdl-options.json",
           "YTDL_OPTIONS_PRESETS_FILE": "/config/ytdl-presets.json",
           "OUTPUT_TEMPLATE": "%(title)s.%(ext)s",
           "OUTPUT_TEMPLATE_PLAYLIST": "%(playlist_channel,playlist_uploader&[{}] - |)s%(playlist_title|.)s/"
                                       "%(playlist_index&{:02d} - |)s%(title)s.%(ext)s",
           "POT_SERVER_HOST": "127.0.0.1", "CHOWN_DIRS": "false", "CORS_ALLOWED_ORIGINS": "${CORS_ALLOWED_ORIGINS}"}
env = {k: str(v) for k, v in (s.get("environment") or {}).items()}
checar(env == ESP_ENV, f"environment (sobra/diverge: {sorted(set(env.items()) ^ set(ESP_ENV.items()))})")
interp = set(re.findall(r"(?<!\$)\$\{([A-Za-z_][A-Za-z0-9_]*)", texto))
checar(interp == {"FQDN", "CORS_ALLOWED_ORIGINS"}, f"interpolações = FQDN e CORS_ALLOWED_ORIGINS (achado: {sorted(interp)})")
checar(":-" not in texto and ":?" not in texto, "nenhum `${VAR:-padrão}`")

binds = {str(v.get("target")): str(v.get("source")) for v in s.get("volumes") or []
         if isinstance(v, dict) and v.get("type") == "bind"}
binds |= {str(v).split(":")[1]: str(v).split(":")[0] for v in s.get("volumes") or [] if isinstance(v, str)}
checar(binds.get("/state") == "/srv/containers/metube/state",
       f"estado em /srv/containers/metube (achado: {binds})")
checar(set(binds) == {"/downloads", "/state"}, f"só os dois binds (achado: {sorted(binds)})")

# ytdl-options por configs:, no caminho do YTDL_OPTIONS_FILE, conteúdo exato e sem cookie.
cfgs = {str(c.get("target")): c for c in s.get("configs") or [] if isinstance(c, dict)}
checar(set(cfgs) == {"/config/ytdl-options.json", "/config/ytdl-presets.json"},
       f"configs só ytdl-options e ytdl-presets (achado: {sorted(cfgs)})")
cfg = cfgs.get("/config/ytdl-options.json") or {}
topo = (compose.get("configs") or {}).get(cfg.get("source")) or {}
checar(cfg.get("target") == env.get("YTDL_OPTIONS_FILE") and topo.get("file") == "./ytdl-options.json",
       "config ytdl-options montado no YTDL_OPTIONS_FILE, do ./ytdl-options.json")
checar(re.fullmatch(r"metube_ytdl_options_v\d+", str(topo.get("name"))) is not None,
       "config com name versionado (config do Swarm é imutável: conteúdo novo pede nome novo)")
ESP_JSON = {"format": "bv*[height<=720][vcodec^=avc1]+ba[acodec^=mp4a]/bv*[height<=720][vcodec^=avc1]+ba/"
                      "bv*[height<=1080][vcodec^=avc1]+ba[acodec^=mp4a]/bv*[height<=1080][vcodec^=avc1]+ba/"
                      "b[height<=1080][vcodec^=avc1]",
            "format_sort": ["vcodec:h264", "res", "fps"], "merge_output_format": "mp4",
            "concurrent_fragment_downloads": 4, "noplaylist": False}
try:
    yt = json.loads(ler(REPO / DIR / "ytdl-options.json", f"{DIR}/ytdl-options.json") or "null")
except json.JSONDecodeError:
    yt = None
checar(yt == ESP_JSON, "ytdl-options com o conteúdo do desenho")
checar(isinstance(yt, dict) and not any("cookie" in k.lower() for k in yt), "ytdl-options sem chave de cookie")

# Presets: escolhidos por download, nunca globais. hotmart só acrescenta os dois cabeçalhos
# do player embutido; sem cookie, token nem URL de aula (o repo é público).
pcfg = cfgs.get("/config/ytdl-presets.json") or {}
ptopo = (compose.get("configs") or {}).get(pcfg.get("source")) or {}
checar(pcfg.get("target") == env.get("YTDL_OPTIONS_PRESETS_FILE") and ptopo.get("file") == "./ytdl-presets.json",
       "config ytdl-presets montado no YTDL_OPTIONS_PRESETS_FILE, do ./ytdl-presets.json")
checar(re.fullmatch(r"metube_ytdl_presets_v\d+", str(ptopo.get("name"))) is not None,
       "config de presets com name versionado")
ESP_PRESETS = {"hotmart": {"http_headers": {"Referer": "https://cf-embed.play.hotmart.com/",
                                            "Origin": "https://cf-embed.play.hotmart.com"}}}
try:
    pr = json.loads(ler(REPO / DIR / "ytdl-presets.json", f"{DIR}/ytdl-presets.json") or "null")
except json.JSONDecodeError:
    pr = None
checar(pr == ESP_PRESETS, "ytdl-presets = só hotmart com Referer e Origin")
checar(isinstance(yt, dict) and "http_headers" not in yt, "cabeçalho da Hotmart fora do ytdl-options global")

# --- playbook 04 ---
play = (yaml.safe_load(ler(RAIZ / "playbooks/04-stack-management.yml", "playbooks/04-stack-management.yml")) or [{}])[0]
pv = play.get("vars") or {}
t04 = play.get("tasks") or []
dep_i = next((i for i, t in enumerate(t04) if (t.get("vars") or {}).get("stack_name") == "metube"), None)
checar(dep_i is not None, "04: deploy da stack metube")
d = t04[dep_i] if dep_i is not None else {}
dv = d.get("vars") or {}
checar("portainer_stack.yml" in str(modulo(d, "include_tasks")) and d.get("no_log") is True,
       "04: deploy pelo portainer_stack.yml com no_log")
checar(dv.get("stack_compose_path") == f"{DIR}/compose.yml" and dv.get("stack_repo_url") == "{{ github_repo_url }}"
       and dv.get("stack_repo_ref") == "{{ github_repo_branch }}", "04: compose, repo e ref do metube")
se = {e.get("name"): e.get("value") for e in dv.get("stack_env") or []}
checar(se == {"FQDN": "{{ fqdn_metube }}", "CORS_ALLOWED_ORIGINS": "https://www.youtube.com,moz-extension://cc695079-bc40-444e-89bf-9801b2e0e7cf,moz-extension://a8fdf81f-a48f-4950-95bc-c4677f968b37"},
       f"04: stack_env = FQDN e CORS (achado: {se})")
checar(not any("COOKIE" in str(k).upper() for k in se), "04: nenhum cookie no stack_env")
checar(set(se) == interp, "04: stack_env cobre as interpolações do compose")

restr = [str(c) for c in (dep.get("placement") or {}).get("constraints") or []]
checar(restr == [f"node.hostname == {pv.get('metube_no')}"], f"constraint = metube_no do 04 (achado: {restr})")
prox = yaml.safe_load(ler(RAIZ / "inventories/prod/group_vars/proxmox/10-defaults.yml",
                          "inventories/prod/group_vars/proxmox/10-defaults.yml")) or {}
checar(binds.get("/downloads") == pv.get("metube_fila_mountpoint") == prox.get("metube_fila_mountpoint"),
       "/downloads = metube_fila_mountpoint do 04 = o do group_vars/proxmox")
checar(pv.get("metube_no") == prox.get("metube_hostname"), "metube_no do 04 = metube_hostname do group_vars/proxmox")
checar(pv.get("metube_dir") == "/srv/containers/metube", "04: metube_dir em /srv/containers/metube")

antes = t04[:dep_i] if dep_i is not None else []
fm = next((t for t in antes if (modulo(t, "command") or {}).get("argv", [None])[0] == "findmnt"), {})
fm_argv = (modulo(fm, "command") or {}).get("argv") or []
checar(fm_argv == ["findmnt", "-rn", "-o", "FSTYPE", "--mountpoint", "{{ metube_fila_mountpoint }}"]
       and fm.get("failed_when") is False, "04: findmnt --mountpoint (só mountinfo, sem stat) antes do deploy")
reg = fm.get("register") or "_sem_reg"
ast = next((t for t in antes if reg in str((modulo(t, "assert") or {}).get("that"))), {})
that = (modulo(ast, "assert") or {}).get("that") or []


def fila_ok(rc, out):
    return bool(that) and all(avalia(c, **{reg: {"rc": rc, "stdout": out}}) for c in that)


checar(fila_ok(0, "cifs\n") and fila_ok(0, "smb3") and not fila_ok(0, "ext4") and not fila_ok(1, "")
       and not fila_ok(0, ""), "04: fila aceita cifs/smb3; fs do host ou sem mp0 para o play")
msg = str((modulo(ast, "assert") or {}).get("fail_msg"))
checar("11-metube-nas.yml" in msg and "pct reboot" in msg, "04: mensagem manda rodar o 11 e cita o pct reboot")
mk = next((t for t in antes if str((modulo(t, "file") or {}).get("path")) == "{{ metube_dir }}/{{ item }}"), {})
f = modulo(mk, "file") or {}
checar(mk.get("loop") == ["state"] and (f.get("state"), f.get("owner"), f.get("group"), f.get("mode"))
       == ("directory", "1001", "100", "0750"), "04: estado 1001:100 0750 antes do deploy")
checar(antes.index(ast) < antes.index(mk) if ast in antes and mk in antes else False,
       "04: a fila é conferida antes de criar qualquer coisa no nó")

sf = next((modulo(t, "set_fact") for t in antes if "_metube_nos" in (modulo(t, "set_fact") or {})), {})
nos_expr = sf.get("_metube_nos", "[]")
na = next((t for t in antes if (modulo(t, "command") or {}).get("argv", [None])[:3] == ["docker", "node", "inspect"]), {})
reg_na = na.get("register") or "_sem_na"
HV = {"node1": {"inventory_hostname": "node1", "ansible_host": "192.0.2.1"},
      "node2": {"inventory_hostname": "node2", "ansible_host": "192.0.2.2"}}
achado = [avalia(nos_expr, hostvars=HV, groups={"homelab": ["node1", "node2"]}, **{reg_na: {"stdout": a}})
          for a in ("192.0.2.2\n", "192.0.2.9\n")]
checar("{{ metube_no }}" in ((modulo(na, "command") or {}).get("argv") or []) and achado == [["node2"], []],
       f"04: nó do MeTube = host do inventário com o ansible_host do Swarm (achado: {achado})")
checar(fm.get("delegate_to") == mk.get("delegate_to") == "{{ _metube_nos | first }}",
       "04: findmnt e criação dos diretórios rodam no nó do MeTube")

# --- inventário ---
inv = yaml.safe_load(ler(RAIZ / "inventories/_common/all.yml", "inventories/_common/all.yml")) or {}
checar(inv.get("fqdn_metube") == "metube.{{ homelab_domain }}", "inventário: fqdn_metube")

if falhas:
    print(f"\n{len(falhas)} falha(s)")
    sys.exit(1)
print("\ngate do MeTube OK")
