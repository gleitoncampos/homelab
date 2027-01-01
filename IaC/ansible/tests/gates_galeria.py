#!/usr/bin/env python3
"""Gate da Noodle Gallery (docker/_catalog/galeria/swarm/compose.yml e deploy no 04).

Trava o que, se mudar, quebra em silêncio:
- imagens da fábrica por tag e digest, sem porta publicada, atrás de `rede-admin@file`;
- tudo no node02, o único nó com os shares galeria (mp1) e triagem (mp2, só
  leitura); banco e caches no disco local, UPLOAD_LOCATION no share;
- a triagem entra só leitura no container e o 04 recusa o deploy se o mount
  não for cifs ro (e o da galeria cifs rw);
- o serviço de ML com o nome da URL padrão do servidor;
- admin cadastrado pelo 04 depois do deploy, pela API de dentro do container,
  idempotente, com as credenciais do vault pelo stdin e no_log;
- biblioteca externa da triagem garantida pelo 04 depois do admin, pela API,
  idempotente: exclusões do plano, scan diário por cron, watch desligado,
  credenciais pelo stdin e no_log;
- só a parte da galeria tem a tag `galeria` (`--tags galeria` não redeploya
  outra stack).
Os asserts do 04 são avaliados com o Jinja, como o Ansible avalia `that`.
"""
import re
import sys
from pathlib import Path

import yaml
from jinja2 import Environment, StrictUndefined

RAIZ = Path(__file__).resolve().parents[1]
REPO = RAIZ.parents[1]
DIR = "docker/_catalog/galeria/swarm"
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
    return {str(v).split(":", 2)[1]: ":".join([str(v).split(":")[0]] + str(v).split(":")[2:])
            for v in svc.get("volumes") or [] if isinstance(v, str)}


# --- compose ---
texto = ler(REPO / DIR / "compose.yml", f"{DIR}/compose.yml")
compose = yaml.safe_load(texto) if texto else {}
svcs = compose.get("services") or {}
ML = "immich-machine-learning"
checar(set(svcs) == {"server", ML, "redis", "database"}, f"serviços server, {ML}, redis e database (achado: {sorted(svcs)})")

# (tag, digest, repositório): digest inteiro não vai literal (o pre-commit barra
# hex de 64) e o repositório por último ("valkey" seguido de valor parece chave).
IMG = {"server": ("v6.0.1-r10", "07693096d48b", "gallery-server"),
       ML: ("v6.0.1-r10", "898533a0be39", "gallery-ml"),
       "redis": ("9.2.2-alpine-r10", "9031f079b9cd", "valkey"),
       "database": ("19-vectorchord1.5.0-r10", "5836733935c8", "postgres-vectorchord")}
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
           == [f"node.hostname == {pv.get('galeria_no')}"], f"{nome}: constraint = galeria_no do 04")
    checar(bool(lim.get("cpus")) and bool(lim.get("memory")) and bool(lim.get("pids")), f"{nome}: limits cpus, memory e pids")
    checar(bool((s.get("healthcheck") or {}).get("test")), f"{nome}: healthcheck")
    checar(not s.get("labels"), f"{nome}: label só em deploy.labels")

db = svcs.get("database") or {}
mem_db = str((((db.get("deploy") or {}).get("resources") or {}).get("limits") or {}).get("memory", "0M"))
checar(mem_db.endswith("M") and int(mem_db[:-1]) >= 2048, f"database: limite de memória ≥ 2 GB (achado: {mem_db})")
shm = [v for v in db.get("volumes") or [] if isinstance(v, dict) and v.get("target") == "/dev/shm"]
checar(len(shm) == 1 and shm[0].get("type") == "tmpfs", "database: /dev/shm em tmpfs (shm_size não vale no Swarm)")

srv = svcs.get("server") or {}
checar(all(str((svcs.get(n) or {}).get("user")) == "1000:1000" for n in ("server", ML)), "server e ML: user 1000:1000 (uid do share)")
checar(srv.get("networks") == ["traefik_public", "galeria"], "server: traefik_public e galeria")
checar(all((svcs.get(n) or {}).get("networks") == ["galeria"] for n in (ML, "redis", "database")), "ML, redis e database só na rede interna")
checar(((compose.get("networks") or {}).get("traefik_public") or {}).get("external") is True, "traefik_public externa")

lbs = dict(str(x).split("=", 1) for x in (srv.get("deploy") or {}).get("labels") or [])
R = "traefik.http.routers.galeria."
ESP_LB = {"traefik.enable": "true", R + "rule": 'Host("${FQDN}")', R + "entrypoints": "websecure",
          R + "tls.certresolver": "cloudflare", R + "middlewares": "rede-admin@file", R + "service": "galeria",
          "traefik.http.services.galeria.loadbalancer.server.port": "2283"}
checar(lbs == ESP_LB, f"labels do Traefik (sobra/diverge: {sorted(set(lbs.items()) ^ set(ESP_LB.items()))})")

env = {k: str(v) for k, v in (srv.get("environment") or {}).items()}
ESP_ENV = {"DB_HOSTNAME": "tasks.database", "DB_USERNAME": "galeria", "DB_PASSWORD": "${DB_PASSWORD}",
           "DB_DATABASE_NAME": "galeria", "REDIS_HOSTNAME": "tasks.redis",
           "IMMICH_TRUSTED_PROXIES": "${TRUSTED_PROXIES}", "TZ": "America/Sao_Paulo"}
checar(env == ESP_ENV, f"server: environment (sobra/diverge: {sorted(set(env.items()) ^ set(ESP_ENV.items()))})")
checar({k: str(v) for k, v in ((svcs.get(ML) or {}).get("environment") or {}).items()} == {"MACHINE_LEARNING_MODEL_TTL": "300"},
       "ML: MACHINE_LEARNING_MODEL_TTL 300")
dbenv = {k: str(v) for k, v in (db.get("environment") or {}).items()}
checar(dbenv == {"POSTGRES_DB": "galeria", "POSTGRES_USER": "galeria", "POSTGRES_PASSWORD": "${DB_PASSWORD}",
                 "POSTGRES_INITDB_ARGS": "--data-checksums"}, "database: banco e usuário galeria, senha do 04")
checar(not any(k.startswith(("IMMICH_CONFIG", "IMMICH_ALLOW_SETUP")) for s in svcs.values() for k in s.get("environment") or {}),
       "sem arquivo de config travando a UI e sem mexer no cadastro inicial")
interp = set(re.findall(r"(?<!\$)\$\{([A-Za-z_][A-Za-z0-9_]*)", texto))
checar(":-" not in texto and ":?" not in texto, "nenhum `${VAR:-padrão}`")

prox = yaml.safe_load(ler(RAIZ / "inventories/prod/group_vars/proxmox/10-defaults.yml",
                          "inventories/prod/group_vars/proxmox/10-defaults.yml")) or {}
sh = {s.get("share"): s for ct in prox.get("nas_docs_cts") or [] for s in ct.get("shares") or []}
ct201 = next((ct for ct in prox.get("nas_docs_cts") or [] if sh.get("galeria") in (ct.get("shares") or [])), {})
gal, tri, local = pv.get("galeria_share_mountpoint"), pv.get("galeria_triagem_mountpoint"), pv.get("galeria_dir")
checar(gal == (sh.get("galeria") or {}).get("destino") and tri == (sh.get("triagem") or {}).get("destino")
       and (sh.get("triagem") or {}).get("ro") is True and sh.get("triagem") in (ct201.get("shares") or [])
       and pv.get("galeria_no") == ct201.get("hostname"),
       "04: shares e nó da galeria = destinos e hostname do nas_docs_cts, triagem ro")
checar(local == "/srv/containers/galeria", "04: galeria_dir em /srv/containers/galeria")
checar(binds(srv) == {"/data": gal, "/cache": f"{local}/cache", tri: f"{tri}:ro"},
       f"server: /data no share, cache local, triagem :ro (achado: {binds(srv)})")
checar(binds(svcs.get(ML) or {}) == {"/cache": f"{local}/model-cache"}, "ML: cache de modelos local")
checar(binds(db) == {"/var/lib/postgresql": f"{local}/pgdata"}, "database: pgdata local (pasta-mãe do PGDATA do 19)")
checar(binds(svcs.get("redis") or {}) == {"/data": f"{local}/redis"}, "redis: dados locais")

# --- playbook 04 ---
pre = play.get("pre_tasks") or []
t04 = play.get("tasks") or []
val = next((t for t in pre if "validate_vault.yml" in str(modulo(t, "include_tasks"))), {})
checar({"galeria_db_password", "galeria_admin_email", "galeria_admin_name", "galeria_admin_password"}
       <= set((val.get("vars") or {}).get("required_secrets") or []), "04: segredos da galeria no required_secrets")

blocos = [t for t in t04 if t.get("tags") == ["galeria"]]
checar(len(blocos) == 1 and isinstance(blocos[0].get("block"), list), "04: um bloco com a tag galeria")
blk = blocos[0].get("block") if blocos else []
# O nome do playbook 12 ("nas-documentos-galeria") aparece em outras mensagens.
fora = [t.get("name") for t in t04 if t not in blocos and "galeria" in str(t).lower().replace("nas-documentos-galeria", "")]
checar(not fora, f"04: nada da galeria fora do bloco tagueado (achado: {fora})")
checar(not any("galeria" in str(t.get("tags")) for t in t04 if t not in blocos), "04: tag galeria só no bloco")

dep_t = next((t for t in blk if (t.get("vars") or {}).get("stack_name") == "galeria"), {})
inc = modulo(dep_t, "include_tasks") or {}
dv = dep_t.get("vars") or {}
checar(isinstance(inc, dict) and "portainer_stack.yml" in str(inc.get("file")) and (inc.get("apply") or {}).get("tags") == ["galeria"]
       and dep_t.get("no_log") is True, "04: deploy pelo portainer_stack.yml, apply tag galeria, no_log")
checar(dv.get("stack_compose_path") == f"{DIR}/compose.yml" and dv.get("stack_repo_url") == "{{ github_repo_url }}"
       and dv.get("stack_repo_ref") == "{{ github_repo_branch }}", "04: compose, repo e ref da galeria")
se = {e.get("name"): str(e.get("value")) for e in dv.get("stack_env") or []}
checar(se.get("FQDN") == "{{ fqdn_galeria }}" and se.get("DB_PASSWORD") == "{{ galeria_db_password }}"
       and "traefik_subnet" in se.get("TRUSTED_PROXIES", ""), f"04: stack_env FQDN, senha do vault e sub-rede do Swarm (achado: {sorted(se)})")
checar(set(se) == interp, f"04: stack_env = interpolações do compose ({sorted(set(se) ^ interp)})")

antes = blk[:blk.index(dep_t)] if dep_t in blk else []
fm = next((t for t in antes if (modulo(t, "command") or {}).get("argv", [None])[0] == "findmnt"), {})
checar((modulo(fm, "command") or {}).get("argv") == ["findmnt", "-rn", "-o", "FSTYPE,OPTIONS", "--mountpoint", "{{ item }}"]
       and fm.get("loop") == ["{{ galeria_share_mountpoint }}", "{{ galeria_triagem_mountpoint }}"]
       and fm.get("failed_when") is False, "04: findmnt dos dois shares (galeria, triagem) antes do deploy")
reg = fm.get("register") or "_sem_reg"
ast = next((t for t in antes if reg in str((modulo(t, "assert") or {}).get("that"))), {})
that = (modulo(ast, "assert") or {}).get("that") or []


def shares_ok(g, t):
    r = {"results": [{"rc": g[0], "stdout": g[1]}, {"rc": t[0], "stdout": t[1]}]}
    return bool(that) and all(avalia(c, **{reg: r}) for c in that)


BOM_G, BOM_T = (0, "cifs rw,relatime,vers=3.0\n"), (0, "cifs ro,relatime,vers=3.0\n")
checar(shares_ok(BOM_G, BOM_T) and shares_ok((0, "smb3 rw,x"), (0, "smb3 ro,x")), "04: aceita galeria cifs rw e triagem cifs ro")
checar(not shares_ok(BOM_G, (0, "cifs rw,relatime")), "04: recusa triagem gravável")
checar(not shares_ok((0, "ext4 rw,relatime"), BOM_T) and not shares_ok(BOM_G, (0, "ext4 ro,relatime")),
       "04: recusa fs do host em qualquer um dos dois")
checar(not shares_ok((1, ""), BOM_T) and not shares_ok(BOM_G, (1, "")) and not shares_ok((0, ""), BOM_T),
       "04: recusa share ausente")
checar(not shares_ok((0, "cifs ro,relatime"), BOM_T), "04: recusa galeria só leitura")
checar("12-nas-documentos-galeria.yml" in str((modulo(ast, "assert") or {}).get("fail_msg")), "04: mensagem manda rodar o 12")
arqs = [t for t in antes if modulo(t, "file")]
checar(len(arqs) == 1 and ast in antes and antes.index(ast) < antes.index(arqs[0]),
       "04: os shares são conferidos antes de criar qualquer diretório")
donos = {i.get("path"): (i.get("owner"), i.get("group")) for i in (arqs[0].get("loop") if arqs else []) or []}
checar(donos == {"cache": ("1000", "1000"), "model-cache": ("1000", "1000"), "pgdata": ("999", "999"), "redis": ("999", "1000")},
       f"04: binds locais com o USER de cada imagem (achado: {donos})")
checar(all(t.get("delegate_to") == "{{ _galeria_nos | first }}" for t in [fm] + arqs), "04: findmnt e diretórios no nó da galeria")

inv = yaml.safe_load(ler(RAIZ / "inventories/_common/all.yml", "inventories/_common/all.yml")) or {}
checar(inv.get("fqdn_galeria") == "galeria.{{ homelab_domain }}", "inventário: fqdn_galeria")

depois = blk[blk.index(dep_t) + 1:] if dep_t in blk else []
esp = next((t for t in depois if "health=healthy" in (modulo(t, "command") or {}).get("argv", [])), {})
cad = next((t for t in depois if "/auth/admin-sign-up" in str((modulo(t, "command") or {}).get("argv"))), {})
ca = (modulo(cad, "command") or {}).get("argv") or []
checar(bool(esp) and esp.get("until") and esp.get("delegate_to") == "{{ _galeria_nos | first }}"
       and "label=com.docker.swarm.service.name=galeria_server" in (modulo(esp, "command") or {}).get("argv", []),
       "04: espera o server saudável no nó antes do cadastro")
checar(bool(cad) and depois.index(esp) < depois.index(cad) if cad and esp else False, "04: cadastro do admin depois do deploy e da espera")
js = str(ca[-1]) if ca else ""
checar(ca[:3] == ["docker", "exec", "-i"] and ca[4:6] == ["node", "-e"] and "isInitialized" in js
       and js.index("isInitialized") < js.index("/auth/admin-sign-up") and "127.0.0.1:2283" in js,
       "04: cadastro por docker exec, só se o servidor não estiver inicializado")
cv = (cad.get("vars") or {}).get("_galeria_admin_corpo") or {}
cs = str((modulo(cad, "command") or {}).get("stdin"))
checar(cs == "{{ _galeria_admin_corpo | to_json }}" and set(cv) == {"email", "password", "name"}
       and all(str(cv.get(k)) == f"{{{{ galeria_admin_{k} }}}}" for k in cv), "04: corpo do cadastro = email, senha e nome do vault")
cs += str(cv)
checar(all(f"galeria_admin_{k}" in cs for k in ("email", "password", "name")) and not any("galeria_admin_" in str(a) for a in ca)
       and cad.get("no_log") is True and cad.get("delegate_to") == "{{ _galeria_nos | first }}",
       "04: credenciais do vault só pelo stdin, fora do argv, com no_log")
fw = str(cad.get("failed_when"))
checar("rc != 0" in fw and "'criado'" in fw and "'inicializado'" in fw and "'criado'" in str(cad.get("changed_when")),
       "04: cadastro falha fora de criado/inicializado e só muda ao criar")

bib = next((t for t in depois if "/libraries" in str((modulo(t, "command") or {}).get("argv"))), {})
ba = (modulo(bib, "command") or {}).get("argv") or []
bjs = str(ba[-1]) if ba else ""
bv = (bib.get("vars") or {}).get("_galeria_biblioteca_corpo") or {}
checar(bool(bib) and bool(cad) and depois.index(cad) < depois.index(bib), "04: biblioteca garantida depois do cadastro do admin")
checar(ba[:3] == ["docker", "exec", "-i"] and ba[4:6] == ["node", "-e"] and "127.0.0.1:2283" in bjs
       and bib.get("delegate_to") == "{{ _galeria_nos | first }}", "04: biblioteca por docker exec no nó da galeria")
checar(bv.get("biblioteca") == {"name": "triagem", "importPaths": ["/mnt/triagem"],
                                "exclusionPatterns": ["**/@eaDir/**", "**/.*/**", "**/#recycle/**"]},
       "04: biblioteca /mnt/triagem com as exclusões do plano")
checar(bv.get("cron") == "0 0 * * *" and "cronExpression: i.cron" in bjs and "watch = { enabled: false }" in bjs
       and "cfg.library.watch.enabled" in bjs, "04: scan diário por cron e watch desligado, corrigidos se diferirem")
checar("x.importPaths.includes(" in bjs and bjs.index("x.importPaths.includes(") < bjs.index("'POST', '/libraries'")
       and "'/scan'" in bjs and "'PUT', '/libraries/'" in bjs, "04: só cria a biblioteca se não houver uma no caminho; scan na criação")
checar(str(bv.get("email")) == "{{ galeria_admin_email }}" and str(bv.get("password")) == "{{ galeria_admin_password }}"
       and str((modulo(bib, "command") or {}).get("stdin")) == "{{ _galeria_biblioteca_corpo | to_json }}"
       and not any("galeria_admin_" in str(x) for x in ba) and bib.get("no_log") is True,
       "04: credenciais da biblioteca só pelo stdin, com no_log")
bf = str(bib.get("failed_when"))
checar("rc != 0" in bf and "(ok|mudou)" in bf and "^mudou" in str(bib.get("changed_when")),
       "04: biblioteca falha fora de ok/mudou e só muda ao mudar")

if falhas:
    print(f"\n{len(falhas)} falha(s)")
    sys.exit(1)
print("\ngate da galeria OK")
