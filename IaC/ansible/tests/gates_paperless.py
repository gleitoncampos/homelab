#!/usr/bin/env python3
"""Gate do paperless-ngx (docker/_catalog/paperless-ngx/swarm/compose.yml e deploy no 04).

Trava o que, se mudar, quebra em silêncio:
- imagens da fábrica por tag e digest, sem porta publicada, atrás de `rede-admin@file`;
- tudo no node01, o único nó com o share paperless (mp0 do 12); banco, índice e
  broker no disco local, media/consume/export no share;
- OCR em português da imagem (sem PAPERLESS_OCR_LANGUAGES, que instala como root);
- superusuário do init da imagem: usuário pelo env, senha só por docker secret
  externo, criado pelo 04 do vault e sem newline;
- o 04 confere o fstype do share antes de criar qualquer coisa e só a parte do
  paperless tem a tag `paperless` (`--tags paperless` não redeploya outra stack).
Os asserts do 04 são avaliados com o Jinja, como o Ansible avalia `that`.
"""
import re
import sys
from pathlib import Path

import yaml
from jinja2 import Environment, StrictUndefined

RAIZ = Path(__file__).resolve().parents[1]
REPO = RAIZ.parents[1]
DIR = "docker/_catalog/paperless-ngx/swarm"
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


def binds(svc):
    return {str(v).split(":")[1]: str(v).split(":")[0] for v in svc.get("volumes") or [] if isinstance(v, str)}


# --- compose ---
texto = ler(REPO / DIR / "compose.yml", f"{DIR}/compose.yml")
compose = yaml.safe_load(texto) if texto else {}
svcs = compose.get("services") or {}
checar(set(svcs) == {"broker", "db", "webserver"}, f"serviços broker, db e webserver, sem tika/gotenberg (achado: {sorted(svcs)})")

# Digest inteiro não vai literal (o pre-commit barra hex de 64): forma completa + 12 primeiros.
# (tag, digest, repositório): o repositório por último, porque "valkey" seguido
# de valor parece chave para o betterleaks.
IMG = {"broker": ("9.2.2-alpine-r10", "9031f079b9cd", "valkey"),
       "db": ("18.7-trixie-r10", "3d34326e7f41", "postgres"),
       "webserver": ("3.6.3-r10", "10e65547cef2", "paperless-ngx")}
for nome, (tag, dig, repo) in IMG.items():
    ref = f"ghcr.io/gleitoncampos/{repo}:{tag}"
    img = str((svcs.get(nome) or {}).get("image"))
    checar(re.fullmatch(re.escape(f"{ref}@sha256:{dig}") + "[0-9a-f]{52}", img) is not None,
           f"{nome}: imagem {ref}@sha256:{dig}… (achado: {img})")

play = (yaml.safe_load(ler(RAIZ / "playbooks/04-stack-management.yml", "playbooks/04-stack-management.yml")) or [{}])[0]
pv = play.get("vars") or {}
for nome, s in svcs.items():
    dep = s.get("deploy") or {}
    lim = (dep.get("resources") or {}).get("limits") or {}
    checar("ports" not in s, f"{nome}: sem ports:")
    checar(s.get("cap_drop") == ["ALL"], f"{nome}: cap_drop [ALL]")
    checar(dep.get("mode") == "replicated" and dep.get("replicas") == 1, f"{nome}: uma réplica")
    checar([str(c) for c in (dep.get("placement") or {}).get("constraints") or []]
           == [f"node.hostname == {pv.get('paperless_no')}"], f"{nome}: constraint = paperless_no do 04")
    checar(bool(lim.get("cpus")) and bool(lim.get("memory")) and bool(lim.get("pids")), f"{nome}: limits cpus, memory e pids")
    checar(bool((s.get("healthcheck") or {}).get("test")), f"{nome}: healthcheck")
    checar(not s.get("labels"), f"{nome}: label só em deploy.labels")

w = svcs.get("webserver") or {}
wdep = w.get("deploy") or {}
checar(str(w.get("user")) == "1000:1000", "webserver: user 1000:1000 (uid do share no mount)")
checar(w.get("networks") == ["traefik_public", "paperless"], "webserver: traefik_public e paperless")
checar(all((svcs.get(n) or {}).get("networks") == ["paperless"] for n in ("broker", "db")), "broker e db só na rede interna")
checar(((compose.get("networks") or {}).get("traefik_public") or {}).get("external") is True, "traefik_public externa")

lbs = dict(str(x).split("=", 1) for x in wdep.get("labels") or [])
R = "traefik.http.routers.paperless."
ESP_LB = {"traefik.enable": "true", R + "rule": 'Host("${FQDN}")', R + "entrypoints": "websecure",
          R + "tls.certresolver": "cloudflare", R + "middlewares": "rede-admin@file", R + "service": "paperless",
          "traefik.http.services.paperless.loadbalancer.server.port": "8000"}
checar(lbs == ESP_LB, f"labels do Traefik (sobra/diverge: {sorted(set(lbs.items()) ^ set(ESP_LB.items()))})")

env = {k: str(v) for k, v in (w.get("environment") or {}).items()}
ESP_ENV = {"PAPERLESS_DBENGINE": "postgresql", "PAPERLESS_DBHOST": "tasks.db", "PAPERLESS_DBPASS": "${POSTGRES_PASSWORD}",
           "PAPERLESS_REDIS": "redis://tasks.broker:6379", "PAPERLESS_SECRET_KEY": "${PAPERLESS_SECRET_KEY}",
           "PAPERLESS_URL": "https://${FQDN}", "PAPERLESS_TRUSTED_PROXIES": "${TRUSTED_PROXIES}",
           "PAPERLESS_TIME_ZONE": "America/Sao_Paulo", "PAPERLESS_OCR_LANGUAGE": "por+eng",
           "PAPERLESS_WEBSERVER_WORKERS": "1", "PAPERLESS_TASK_WORKERS": "1", "PAPERLESS_THREADS_PER_WORKER": "1",
           "PAPERLESS_CONSUMER_POLLING_INTERVAL": "60", "PAPERLESS_CONSUMER_RECURSIVE": "true",
           "PAPERLESS_CONSUMER_SUBDIRS_AS_TAGS": "true", "PAPERLESS_ADMIN_USER": "${ADMIN_USER}",
           "PAPERLESS_ADMIN_PASSWORD_FILE": "/run/secrets/paperless_admin_password"}
checar(env == ESP_ENV, f"webserver: environment (sobra/diverge: {sorted(set(env.items()) ^ set(ESP_ENV.items()))})")
checar(not any(re.match(r"PAPERLESS_(ADMIN_PASSWORD$|OCR_LANGUAGES|ACCOUNT_ALLOW_SIGNUPS)", k) for s in svcs.values() for k in s.get("environment") or {}),
       "senha do admin só por arquivo, sem OCR_LANGUAGES e sem cadastro aberto")
checar(w.get("secrets") == ["paperless_admin_password"] and all(not (svcs.get(n) or {}).get("secrets") for n in ("broker", "db"))
       and compose.get("secrets") == {"paperless_admin_password": {"external": True}},
       "webserver: secret externo paperless_admin_password, só nele")
dbenv = {k: str(v) for k, v in ((svcs.get("db") or {}).get("environment") or {}).items()}
checar(dbenv == {"POSTGRES_DB": "paperless", "POSTGRES_USER": "paperless", "POSTGRES_PASSWORD": "${POSTGRES_PASSWORD}"},
       "db: banco e usuário paperless, senha do 04")
interp = set(re.findall(r"(?<!\$)\$\{([A-Za-z_][A-Za-z0-9_]*)", texto))
checar(":-" not in texto and ":?" not in texto, "nenhum `${VAR:-padrão}`")

prox = yaml.safe_load(ler(RAIZ / "inventories/prod/group_vars/proxmox/10-defaults.yml",
                          "inventories/prod/group_vars/proxmox/10-defaults.yml")) or {}
share = next((s for ct in prox.get("nas_docs_cts") or [] for s in ct.get("shares") or [] if s.get("share") == "paperless"), {})
ct200 = next((ct for ct in prox.get("nas_docs_cts") or [] if share in (ct.get("shares") or [])), {})
mnt, local = pv.get("paperless_share_mountpoint"), pv.get("paperless_dir")
checar(mnt == share.get("destino") and pv.get("paperless_no") == ct200.get("hostname"),
       "04: share e nó do paperless = destino e hostname do nas_docs_cts")
checar(local == "/srv/containers/paperless-ngx", "04: paperless_dir em /srv/containers/paperless-ngx")
B = "/usr/src/paperless/"
checar(binds(w) == {B + "data": f"{local}/data", B + "media": f"{mnt}/media", B + "consume": f"{mnt}/consume",
                    B + "export": f"{mnt}/export"}, f"webserver: data local; media, consume e export no share (achado: {binds(w)})")
checar(binds(svcs.get("db") or {}) == {"/var/lib/postgresql": f"{local}/pgdata"}, "db: pgdata local (pasta-mãe do PGDATA do 18)")
checar(binds(svcs.get("broker") or {}) == {"/data": f"{local}/broker"}, "broker: dados locais")

# --- playbook 04 ---
pre = play.get("pre_tasks") or []
t04 = play.get("tasks") or []
val = next((t for t in pre if "validate_vault.yml" in str(modulo(t, "include_tasks"))), {})
login = next((t for t in t04 if "portainer_login.yml" in str(modulo(t, "include_tasks"))), {})
for nome, t in (("validate_vault", val), ("portainer_login", login)):
    inc = modulo(t, "include_tasks") or {}
    checar(t.get("tags") == ["always"] and isinstance(inc, dict) and (inc.get("apply") or {}).get("tags") == ["always"],
           f"04: {nome} com tag always no include e no apply (roda com --tags paperless)")
req = (val.get("vars") or {}).get("required_secrets") or []
checar({"paperless_secret_key", "paperless_postgres_password", "paperless_admin_user", "paperless_admin_password"} <= set(req),
       "04: segredos do paperless no required_secrets")
checar(not any("postgres_paperless_password" in str(t) for t in pre + t04), "04: nada usa o nome antigo postgres_paperless_password")

blocos = [t for t in t04 if t.get("tags") == ["paperless"]]
checar(len(blocos) == 1 and isinstance(blocos[0].get("block"), list), "04: um bloco com a tag paperless")
blk = blocos[0].get("block") if blocos else []
fora = [t.get("name") for t in t04 if t not in blocos and "paperless" in str(t).lower()]
checar(not fora, f"04: nada do paperless fora do bloco tagueado (achado: {fora})")
tags_outros = [t.get("name") for t in t04 if t not in blocos and t is not login and t.get("tags") not in (None, ["galeria"], ["syncthing-darkhold"])]
checar(not tags_outros, f"04: Securo e MeTube sem tag, ficam fora do --tags paperless (achado: {tags_outros})")

dep_t = next((t for t in blk if (t.get("vars") or {}).get("stack_name") == "paperless"), {})
inc = modulo(dep_t, "include_tasks") or {}
dv = dep_t.get("vars") or {}
checar(isinstance(inc, dict) and "portainer_stack.yml" in str(inc.get("file")) and (inc.get("apply") or {}).get("tags") == ["paperless"]
       and dep_t.get("no_log") is True, "04: deploy pelo portainer_stack.yml, apply tag paperless, no_log")
checar(dv.get("stack_compose_path") == f"{DIR}/compose.yml" and dv.get("stack_repo_url") == "{{ github_repo_url }}"
       and dv.get("stack_repo_ref") == "{{ github_repo_branch }}", "04: compose, repo e ref do paperless")
se = {e.get("name"): str(e.get("value")) for e in dv.get("stack_env") or []}
checar(se.get("FQDN") == "{{ fqdn_paperless }}" and se.get("POSTGRES_PASSWORD") == "{{ paperless_postgres_password }}"
       and se.get("PAPERLESS_SECRET_KEY") == "{{ paperless_secret_key }}" and "_traefik_subnet" in se.get("TRUSTED_PROXIES", "")
       and se.get("ADMIN_USER") == "{{ paperless_admin_user }}",
       f"04: stack_env FQDN, senhas do vault e sub-rede lida do Swarm (achado: {sorted(se)})")
checar(set(se) == interp, f"04: stack_env = interpolações do compose ({sorted(set(se) ^ interp)})")

antes = blk[:blk.index(dep_t)] if dep_t in blk else []
sec = next((t for t in antes if (modulo(t, "command") or {}).get("argv", [])[:3] == ["docker", "secret", "create"]), {})
sc = modulo(sec, "command") or {}
sreg = next((t.get("register") for t in antes if (modulo(t, "command") or {}).get("argv", [])[:3] == ["docker", "secret", "inspect"]
             and (modulo(t, "command") or {}).get("argv", [])[-1] == "paperless_admin_password" and t.get("failed_when") is False), None)


def cria(rc):
    return bool(sreg) and avalia(sec.get("when"), **{sreg: {"rc": rc}})


checar(sc.get("argv") == ["docker", "secret", "create", "paperless_admin_password", "-"]
       and sc.get("stdin") == "{{ paperless_admin_password }}" and sc.get("stdin_add_newline") is False and sec.get("no_log") is True,
       "04: secret criado do vault pelo stdin, sem newline e com no_log, antes do deploy")
checar(cria(1) and not cria(0), "04: secret só é criado se o inspect não achar (imutável, não recria)")
fm = next((t for t in antes if (modulo(t, "command") or {}).get("argv", [None])[0] == "findmnt"), {})
checar((modulo(fm, "command") or {}).get("argv") == ["findmnt", "-rn", "-o", "FSTYPE", "--mountpoint", "{{ paperless_share_mountpoint }}"]
       and fm.get("failed_when") is False, "04: findmnt --mountpoint do share antes do deploy")
reg = fm.get("register") or "_sem_reg"
ast = next((t for t in antes if reg in str((modulo(t, "assert") or {}).get("that"))), {})
that = (modulo(ast, "assert") or {}).get("that") or []


def share_ok(rc, out):
    return bool(that) and all(avalia(c, **{reg: {"rc": rc, "stdout": out}}) for c in that)


checar(share_ok(0, "cifs\n") and share_ok(0, "smb3") and not share_ok(0, "ext4") and not share_ok(1, "")
       and not share_ok(0, ""), "04: share aceita cifs/smb3; fs do host ou sem mp0 para o play")
checar("12-nas-documentos-galeria.yml" in str((modulo(ast, "assert") or {}).get("fail_msg")), "04: mensagem manda rodar o 12")
arqs = [t for t in antes if modulo(t, "file")]
checar(len(arqs) == 2 and all(antes.index(ast) < antes.index(t) for t in arqs) if ast in antes else False,
       "04: o share é conferido antes de criar qualquer diretório")
locais = next((t for t in arqs if "paperless_dir" in str((modulo(t, "file") or {}).get("path"))), {})
donos = {i.get("path"): (i.get("owner"), i.get("group")) for i in locais.get("loop") or []}
checar(donos == {"data": ("1000", "1000"), "pgdata": ("999", "999"), "broker": ("999", "1000")},
       f"04: binds locais com o USER de cada imagem (achado: {donos})")
checar(all(t.get("delegate_to") == "{{ _paperless_nos | first }}" for t in [fm] + arqs), "04: findmnt e diretórios no nó do paperless")

inv = yaml.safe_load(ler(RAIZ / "inventories/_common/all.yml", "inventories/_common/all.yml")) or {}
checar(inv.get("fqdn_paperless") == "paperless.{{ homelab_domain }}", "inventário: fqdn_paperless")

if falhas:
    print(f"\n{len(falhas)} falha(s)")
    sys.exit(1)
print("\ngate do paperless OK")
