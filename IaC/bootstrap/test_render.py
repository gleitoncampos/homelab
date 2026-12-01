#!/usr/bin/env python3
"""
test_render.py — exercita os renderizadores contra os CONSUMIDORES REAIS.

Não contra aproximações: `ansible-inventory` para o hosts.ini (que já rejeitou
um arquivo aparentemente válido nesta base), yaml.safe_load para o vault, e o
próprio motor de regex do gate para os padrões.

Sem framework: são asserts, rodam com `python3 IaC/bootstrap/test_render.py` e
não acrescentam dependência a um repositório que não tem suíte de testes.

    python3 IaC/bootstrap/test_render.py
"""
import importlib.util, sys, yaml, configparser, io, re, pathlib
spec = importlib.util.spec_from_file_location("bs", pathlib.Path(__file__).parent / "bootstrap.py")
bs = importlib.util.module_from_spec(spec); spec.loader.exec_module(bs)

resp = {
  "dominio": "homelab.example", "admin_user": "netadmin",
  "dominio_admin_user": "netadmin", "alerta_email": "ops@homelab.example",
  "ssh_user": "nuvidio", "outros_hostnames": ["nas-um", "fw-um"],
  "wifi": {"main": "lab", "iot": "lab-iot", "media": "lab-tv", "guest": "lab-vis"},
  "rede_atual": {"gateway": "192.0.2.1", "manager": "192.0.2.10", "worker": "",
                 "hypervisor1": "192.0.2.5", "hypervisor2": "192.0.2.6", "omv": "192.0.2.15",
                 "opnsense": "192.0.2.2", "openwrt": "", "dev": "",
                 "ntp_interno": "192.0.2.1"},
  "nos": {"primario": {"nome": "no-um"}, "secundario": {"nome": "no-dois"}},
  "rede_alvo": {"cidr": 24, "gateway": "198.51.100.1", "manager": "198.51.100.10",
                "worker": "198.51.100.11", "omv": "198.51.100.15", "dev": "198.51.100.20"},
  "opnsense_wan_pci_id": "0000:05:00.0",
  "opnsense_wan2_pci_id": "0000:04:00.0",
  "omv_hba_pci_id": "0000:05:00.0",
  "proxmox": {"backup_storage_primario": "nas-bkp-1",
              "backup_storage_secundario": "nas-bkp-2",
              "backup_share": "backup",
              "backup_vmids": [100, 200], "wan_interface": "enp5s0"},
}
seg, humanas = {}, []
for k, t, h, d in bs.GENERATED:
    seg[k] = bs.gen(t)
    if h: humanas.append((d, k, seg[k]))
for k, *_ in bs.EXTERNAL: seg[k] = "valor-de-teste"
pub = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAITESTE homelab"

# 1) vault  -> precisa ser YAML válido e conter as chaves esperadas
for env in ("prod", "dev"):
    txt = bs.render_vault(env, resp, seg, pub)
    d = yaml.safe_load(txt)
    faltando = [k for k, *_ in bs.GENERATED if k not in d] + [k for k in bs.OPNSENSE_SEGREDOS if k not in d]
    assert not faltando, f"vault {env} sem: {faltando}"
    assert d["homelab_domain"] == "homelab.example"
    print(f"  OK vault/{env}: YAML valido, {len(d)} chaves")

# 1b) todo segredo que algum playbook exige no gate do vault (`required_secrets`)
#     tem de sair do bootstrap. `portainer_agent_secret` não saía e o
#     02-bootstrap-cluster abortava no gate (13/10/2026).
#     Sem pendência: pve_exporter_* saiu do bootstrap em 13/10/2026 (usuário
#     prometheus@pve só leitura, senha gerada, igual nos dois hosts).
PENDENTE = set()
NAO_VAULT = {"system_user"}  # vem do 99-local.yml, testado em 2b
def _exigidos(no, acc):
    if isinstance(no, dict):
        if isinstance(no.get("required_secrets"), list): acc.update(no["required_secrets"])
        for x in no.values(): _exigidos(x, acc)
    elif isinstance(no, list):
        for x in no: _exigidos(x, acc)
_raiz_pb = pathlib.Path(__file__).resolve().parents[1] / "ansible" / "playbooks"
for env in ("prod", "dev"):
    d = yaml.safe_load(bs.render_vault(env, resp, seg, pub))
    for pb in sorted(_raiz_pb.rglob("*.yml")):
        acc = set(); _exigidos(yaml.safe_load(pb.read_text(encoding="utf-8")), acc)
        sem = sorted(acc - set(d) - NAO_VAULT - PENDENTE)
        assert not sem, f"vault {env} não gera {sem}, exigido por {pb.relative_to(_raiz_pb)}"
print("  OK vault: gera todo segredo que os playbooks exigem")

# O hulk e o backup do Proxmox usam a MESMA conta SMB do OMV (`smb`): a senha
# do hulk tem de ser a que o 00-omv-setup.yml grava nela.
for env in ("prod", "dev"):
    d = yaml.safe_load(bs.render_vault(env, resp, seg, pub))
    assert d["kamartaj_smb_password"] == d["proxmox_backup_share_password"], \
        f"vault {env}: kamartaj_smb_password diverge da senha da conta SMB do OMV"
print("  OK vault: senha SMB do hulk igual à da conta do backup")

# Exporter do Proxmox: usuário DEDICADO só leitura, nunca root@pam; senha (e não
# token) porque os dois hipervisores não são cluster — token tem valor diferente por
# host, e o exporter usa UMA credencial para os dois (13/10/2026).
d = yaml.safe_load(bs.render_vault("prod", resp, seg, pub))
assert d.get("pve_exporter_user") == "prometheus@pve", f"pve_exporter_user: {d.get('pve_exporter_user')!r}"
assert len(d.get("pve_exporter_password") or "") >= 16, "pve_exporter_password não gerada"
assert not any(k.startswith("pve_exporter_token") for k, *_ in bs.EXTERNAL), "bootstrap ainda pergunta token do exporter"
print("  OK exporter do Proxmox: prometheus@pve com senha gerada, sem token")

# prod e dev precisam ter senha de banco DIFERENTE (isolamento)
p = yaml.safe_load(bs.render_vault("prod", resp, seg, pub))
v = yaml.safe_load(bs.render_vault("dev", resp, seg, pub))
assert p["postgres_paperless_password"] != v["postgres_paperless_password"], "prod e dev com a MESMA senha de banco"
print("  OK isolamento prod/dev: senhas de banco distintas")

# Securo: cinco segredos gerados (hex, de máquina) e quatro externos opcionais.
# A senha do Postgres vai dentro da DATABASE_URL: base64 com `/` ou `+` quebraria
# a URL, então o valor próprio de dev também tem de ser hex (não `gen("senha")`).
SECURO_GERADAS = ("securo_secret_key", "securo_postgres_password",
                  "securo_agents_mcp_jwt_secret", "securo_plugins_runner_token",
                  "securo_plugins_egress_secret")
SECURO_EXTERNAS = ("securo_pluggy_client_id", "securo_pluggy_client_secret",
                   "securo_smtp_username", "securo_smtp_password")
seg_sem_ext = {**seg, **{k: "" for k, *_ in bs.EXTERNAL}}
for env in ("prod", "dev"):
    d = yaml.safe_load(bs.render_vault(env, resp, seg_sem_ext, pub))
    sem = [k for k in SECURO_GERADAS + SECURO_EXTERNAS if k not in d]
    assert not sem, f"vault {env} sem: {sem}"
    for k in SECURO_GERADAS:
        assert re.fullmatch(r"[0-9a-f]{64}", d[k]), f"{env}/{k} não é hex de 64"
    for k in SECURO_EXTERNAS:
        assert d[k] == "", f"{env}/{k} deveria ser '' sem informar, veio {d[k]!r}"
p, v = (yaml.safe_load(bs.render_vault(e, resp, seg, pub)) for e in ("prod", "dev"))
for k in SECURO_GERADAS:
    assert p[k] != v[k], f"{k}: prod e dev com o MESMO valor"
# São segredos de máquina: não perguntados (não humanos) e fora do export.
_tipos = {k: (t, h) for k, t, h, _d in bs.GENERATED}
for k in SECURO_GERADAS:
    assert _tipos[k] == ("hex", False), f"{k}: esperava ('hex', False), veio {_tipos.get(k)}"
    assert all(k != c for _desc, c, _val in humanas), f"{k} entrou nas humanas"
    assert seg[k] not in bs.render_credenciais(humanas), f"VAZOU {k} no arquivo de credenciais"
print("  OK securo: 5 geradas hex (prod != dev), 4 externas vazias, nada vaza para credenciais")

# ntfy: três usuários (alertmanager e nut só escrevem, celular só lê), uma
# senha cada, e o hash bcrypt de cada uma emitido junto — o ntfy lê o hash do
# `auth-users`, nunca a senha. Senha de prod e de dev diferem (isolamento).
NTFY_USUARIOS = ("alertmanager", "celular", "nut")
NTFY_SENHAS = [f"ntfy_{u}_password" for u in NTFY_USUARIOS]
NTFY_HASHES = [f"{c}_hash" for c in NTFY_SENHAS]


def test_vault_gera_senhas_do_ntfy():
    import bcrypt
    vaults = {e: yaml.safe_load(bs.render_vault(e, resp, seg, pub)) for e in ("prod", "dev")}
    for env, d in vaults.items():
        sem = [k for k in NTFY_SENHAS + NTFY_HASHES if not d.get(k)]
        assert not sem, f"vault {env} sem: {sem}"
        for senha, h in zip(NTFY_SENHAS, NTFY_HASHES):
            assert d[h].startswith("$2"), f"{env}/{h} não é bcrypt"
            assert bcrypt.checkpw(d[senha].encode(), d[h].encode()), f"{env}/{h} não confere com {senha}"
            assert len(d[senha]) >= 16, f"{env}/{senha} curta"
        assert len({d[k] for k in NTFY_SENHAS}) == 3, f"{env}: senhas do ntfy repetidas entre si"
    for k in NTFY_SENHAS:
        assert vaults["prod"][k] != vaults["dev"][k], f"{k}: prod e dev com a MESMA senha"
    humanas_ntfy = [k for k, _t, h, _d in bs.GENERATED if k in NTFY_SENHAS and h]
    assert humanas_ntfy == ["ntfy_celular_password"], humanas_ntfy
    assert all(bs.LIMITES_SENHA[k][0] == 16 for k in NTFY_SENHAS), "mínimo 16 ausente"
    print("  OK vault: senhas e hashes bcrypt do ntfy (prod != dev, três distintas)")


test_vault_gera_senhas_do_ntfy()

# 2) hosts.ini -> precisa parsear como INI e ter a var do gateway
ini = bs.render_hosts("prod", resp)
cp = configparser.ConfigParser(allow_no_value=True, delimiters=("=",))
cp.read_string(ini)
assert "all:vars" in cp, "sem [all:vars]"
assert cp["all:vars"]["ntp_interno"] == "true"
assert "\n# node2 ansible_host" in ini, "worker vazio deveria sair comentado"
print(f"  OK hosts.ini: INI valido, secoes={len(cp.sections())}, worker ausente comentado")

# 2b) 99-local.yml de group_vars/all -> system_user e o MESMO ssh_user do
#     hosts.ini: um cria a conta nos nos, o outro entra por ela.
loc = yaml.safe_load(bs.render_local_all(resp))
# mgmt_allowed_cidrs: quem pode chegar às portas administrativas do Swarm
# (9000 do Portainer, 1514 do syslog). Uma faixa só não servia: o syslog vem
# do firewall e do NAS (VLAN 20), do Proxmox (LAN), e o operador da LAN
# (13/10/2026). LAN = gateway atual /24; homelab = gateway-alvo /cidr;
# gerência = <prefixo>.10.0/24, pela convenção <prefixo>.<vlan>.x.
# traefik_admin_cidrs: a mesma lista mais a MAIN (<prefixo>.30.0/24) — quem
# chega às GUIs de equipamento pelo Traefik (middleware `rede-admin`).
assert loc == {"system_user": resp["ssh_user"],
               "mgmt_allowed_cidrs": ["192.0.2.0/24", "198.51.10.0/24", "198.51.100.0/24"],
               "traefik_admin_cidrs": ["192.0.2.0/24", "198.51.10.0/24", "198.51.100.0/24",
                                       "198.51.30.0/24"]}, \
    f"99-local inesperado: {loc}"
assert f"ansible_user={resp['ssh_user']}" in ini, "hosts.ini sem o ssh_user respondido"
print("  OK 99-local: system_user igual ao ansible_user dos nos")

# 3) tfvars -> TODA variavel sem default do variables.tf, e CIDR nos IPs.
#    A lista nao e escrita a mao: ela e LIDA do proprio variables.tf. Uma lista
#    fixa aqui envelhece em silencio — foi o que aconteceu quando o token unico
#    do Proxmox virou um par por no e o teste continuou aprovando o render
#    antigo, que ja nao emitia as chaves novas.
tf = bs.render_tfvars(resp, seg, pub)
_vars_tf = (pathlib.Path(__file__).parent.parent / "terraform/proxmox/variables.tf").read_text()
# `"default" not in bloco` era a versao ingenua e reproduzia o defeito que a
# lista fixa tinha: casava a palavra na DESCRICAO. Duas obrigatorias diziam
# "Sem default:" e "Nao tem default:" no proprio texto, e sumiam da lista sem
# que nada acusasse. Casa a ATRIBUICAO, ancorada em inicio de linha.
obrig = [m.group(1) for m in re.finditer(r'variable\s+"([^"]+)"\s*\{(.*?)\n\}', _vars_tf, re.S)
         if not re.search(r'^\s*default\s*=', m.group(2), re.M)]
assert len(obrig) >= 9, f"parser do variables.tf achou so {len(obrig)} obrigatorias"
# Os quatro tokens sao escritos por
# IaC/ansible/playbooks/00-proxmox-api-token.yml em tokens.auto.tfvars, que o
# Terraform carrega junto pelo sufixo .auto.tfvars. Nao estao no render do
# bootstrap de proposito — um valor, uma fonte. O teste segue cobrindo TODAS as
# obrigatorias: as que nao saem daqui tem que sair do template de la, senao o
# plan trava pedindo variavel.
_tpl_tokens = (pathlib.Path(__file__).parent.parent
               / "ansible/templates/terraform/tokens.auto.tfvars.j2").read_text()
faltando = [k for k in obrig
            if not re.search(rf'^{k}\s*=', tf, re.M)
            and not re.search(rf'^{k}\s*=', _tpl_tokens, re.M)]
assert not faltando, f"nenhum dos dois arquivos de tfvars define: {faltando}"
_no_playbook = [k for k in obrig if re.search(rf'^{k}\s*=', _tpl_tokens, re.M)]
assert len(_no_playbook) == 4, f"esperava 4 tokens vindos do playbook, veio {_no_playbook}"
for k in _no_playbook:
    assert not re.search(rf'^{k}\s*=', tf, re.M), (
        f"{k} sai dos DOIS arquivos — duas fontes para o mesmo segredo")
assert '"198.51.100.10/24"' in tf, "IP do manager sem CIDR"
assert '"198.51.100.1"' in tf, "gateway nao deveria ter CIDR"
# Sem IP do segundo hipervisor, a URL sai COMENTADA — nunca como "https://:8006/",
# que e string nao-vazia e passaria por qualquer checagem de "preenchido".
resp_sem_hv2 = {**resp, "rede_atual": {**resp["rede_atual"], "hypervisor2": ""}}
tf_sem = bs.render_tfvars(resp_sem_hv2, seg, pub)
assert '"https://:8006/"' not in tf_sem, "URL do no secundario sem host"
assert "# proxmox_api_url_secondary" in tf_sem, "deveria sair comentada quando nao ha no 2"
print(f"  OK tfvars: {len(obrig)} obrigatorias cobertas ({len(_no_playbook)} vem do playbook de token), sem sobreposicao")

# 4) secret-patterns -> formato de 3 campos e casa com os nomes
pat = bs.render_patterns(resp)
linhas = [l for l in pat.splitlines() if l and not l.startswith("#")]
assert len(linhas) == 2, f"esperava 2 padroes, veio {len(linhas)}"
for l in linhas:
    assert l.count("%%") == 2, f"formato errado: {l}"
rx = linhas[0].split("%%")[1]
assert re.search(rx, "servidor no-um responde"), "regex nao casa com o hostname"
assert re.search(linhas[1].split("%%")[1], "app.homelab.example"), "regex nao casa com o dominio"
print("  OK secret-patterns: 2 padroes, formato %%, regex casam")

# 5) credenciais -> so as humanas, e nenhuma senha de banco
cred = bs.render_credenciais(humanas)
assert seg["postgres_paperless_password"] not in cred, "VAZOU senha de banco no arquivo de credenciais"
assert seg["portainer_admin_password"] in cred, "senha do Portainer deveria estar"
print(f"  OK credenciais: {len(humanas)} humanas, nenhum segredo de maquina vazado")
print("\n  TODOS OS RENDERS PASSARAM")

# 5a) o que o render do OPNsense consome e SO o vault fornece tem de sair do
#     bootstrap: chave da fixture, menos o que os group_vars versionados
#     definem, menos o que o template cobre com `| default`. A
#     opnsense_tailscale_preauth_key faltava: o apply abortava em "is undefined"
#     escondido atras de no_log, e o `make render-opnsense` passava porque a
#     fixture a define.
_ans = pathlib.Path(__file__).parents[1] / "ansible"
_fix = set(yaml.safe_load((_ans / "tests/fixtures/opnsense.yml").read_text()))
_vers = set()
for _f in list((_ans / "inventories/_common").glob("*.yml")) + [
        _f for _f in (_ans / "inventories/prod/group_vars").rglob("*.yml")
        if _f.name not in ("vault.yml",) and not _f.name.startswith("99-")]:
    _vers |= set(yaml.safe_load(_f.read_text()) or {})
_comdefault = set(re.findall(r"(\w+)\s*\|\s*default\(",
                  "".join(t.read_text() for t in (_ans / "templates/network/opnsense").glob("*.j2"))))
_vk = set(yaml.safe_load(bs.render_vault("prod", resp, seg, pub)))
_falta = _fix - _vers - _comdefault - _vk
assert not _falta, f"o render do OPNsense consome e o vault do bootstrap nao gera: {sorted(_falta)}"
print(f"  OK vault do bootstrap cobre o que so ele fornece ao render do OPNsense ({len(_fix - _vers - _comdefault)} chaves)")

# 5a) senha de PESSOA: recusa igual ao usuario e senha obvia, exige o minimo
#     (12 nas de administrador). Proposta de 12/10/2026, aceita em 14/10: a
#     senha do admin do OPNsense tinha saido igual ao usuario.
import builtins as _bi
_digitadas = iter(["operador-casa", "Operador-Casa", "curta12", "SenhaBoa-com-12", "SenhaBoa-com-12"])
_ask_real = bs.ask_secret
bs.ask_secret = lambda label, obrigatorio=True: next(_digitadas)
_print_real, _ditos = _bi.print, []
_bi.print = lambda *a, **k: _ditos.append(" ".join(map(str, a)))
try:
    _v = bs.perguntar_senha("teste", "sugestao", minimo=12, usuarios=("operador-casa",))
finally:
    _bi.print = _print_real
assert _v == "SenhaBoa-com-12", _v
assert sum("nome de usu" in d for d in _ditos) == 2, _ditos   # usuario, mesma em outra caixa
assert bs.senha_recusada("Admin") and bs.senha_recusada("OPNsense") and not bs.senha_recusada("Admin-x")
assert sum("no mínimo 12" in d for d in _ditos) == 1, _ditos   # curta12
# o admin do OPNsense e perguntado com minimo 12 e com o nome do usuario
_pedidos = []
bs.perguntar_senha = lambda d, sug, **k: (_pedidos.append(k), sug)[1]
bs.segredos_opnsense(None, pub, "homelab.example",
                     {"root_hash": "$2b$x", "pppoe": ""}, admin_user="netadmin")
assert _pedidos and _pedidos[0].get("minimo") == bs.MINIMO_ADMIN == 12, _pedidos
assert "netadmin" in _pedidos[0].get("usuarios", ()), _pedidos
# root do OPNsense: digitada, passa pela mesma regra
_digitadas = iter(["netadmin", "curta", "RaizBoa-com-12c", "RaizBoa-com-12c"])
bs.ask_secret = lambda label, obrigatorio=True: next(_digitadas)
_bi.print = lambda *a, **k: None
try:
    _o, _ = bs.segredos_opnsense(None, pub, "homelab.example", {"pppoe": ""}, admin_user="netadmin")
finally:
    _bi.print = _print_real
assert _o["opnsense_root_password_hash"].startswith(("$2b$", "$2y$")), "root nao aceitou senha valida"
assert next(_digitadas, "fim") == "fim", "root aceitou senha curta ou igual ao usuario"
for _k in ("omv_admin_password", "proxmox_backup_share_password"):
    assert bs.LIMITES_SENHA[_k][0] >= 12, f"{_k} sem minimo de administrador"
bs.ask_secret = _ask_real
print("  OK senha de pessoa: recusa usuario/obvia, minimo 12 nas de administrador")

# 5b) segredos do OPNsense: os seis saem preenchidos, sem pergunta quando o
#     cache ja tem root/PPPoE, e valor existente nunca e trocado.
import base64 as _b64
# Perguntas viram stubs: "Enter" = aceita a sugestão, ou mantém a atual.
_enter = lambda d, sug, **k: None if k.get("atual") else sug
bs.perguntar_senha = _enter
_ssid_real = bs.perguntar_ssid
bs.perguntar_ssid = lambda d, padrao: padrao or "rede-teste"
cache = {"root_hash": bs.bcrypt_hash("raiz-teste"), "pppoe": _b64.b64encode(b"ppp").decode()}
opn, opn_h = bs.segredos_opnsense(None, pub, "homelab.example", cache)
assert all(opn[k] for k in bs.OPNSENSE_SEGREDOS), [k for k in bs.OPNSENSE_SEGREDOS if not opn[k]]
assert opn["opnsense_admin_password_hash"].startswith(("$2b$", "$2y$"))
try:
    import bcrypt as _bc
    assert _bc.checkpw(opn["opnsense_admin_password"].encode(), opn["opnsense_admin_password_hash"].encode()), \
        "hash do admin nao confere com a senha entregue nas credenciais"
except ImportError:
    pass  # sem o modulo, o hash veio do mkpasswd; o prefixo acima ja foi conferido
assert _b64.b64decode(opn["opnsense_admin_authorizedkeys_b64"]).decode().strip() == pub
assert _b64.b64decode(opn["opnsense_gui_cert_crt_b64"]).startswith(b"-----BEGIN CERTIFICATE-----")
assert b"PRIVATE KEY" in _b64.b64decode(opn["opnsense_gui_cert_key_b64"])
assert [c for _d, c, _v in opn_h] == ["opnsense_admin_password"], opn_h
# prod e dev no mesmo cache: mesmo valor, sem regerar
opn2, _ = bs.segredos_opnsense(None, pub, "homelab.example", cache)
assert opn2 == opn, "dev saiu com segredos do OPNsense diferentes de prod"
# hash existente sem senha guardada: NAO inventa senha nova que nao abre nada
ex = {k: "existente" for k in bs.OPNSENSE_SEGREDOS}
opn3, h3 = bs.segredos_opnsense(ex, pub, "homelab.example", {})
assert all(opn3[k] == "existente" for k in bs.OPNSENSE_SEGREDOS), "valor existente foi trocado"
assert not h3 and not opn3["opnsense_admin_password"], "senha entregue sem o hash correspondente"
print("  OK segredos do OPNsense: 6 preenchidos, hash confere, existente preservado")

# 5d) senhas de PESSOA e nomes de Wi-Fi: perguntados (Enter aceita a sugestão),
#     sugestão digitável em teclado ABNT, e --senhas troca só o que mudou.
_resp_w = {**resp, "wifi": {"main": "casa", "iot": "homelab-iot", "media": "tv", "guest": "visita"}}
bs.perguntar_ssid = _ssid_real
bs.ask = lambda label, default="", obrigatorio=True: default or "casa-iot"  # Enter; padrao vazio -> digita
bs.ask_secret = lambda label, obrigatorio=True: ""             # externos (Cloudflare...): Enter
bs.step = lambda *_a: None
seg2, hum2, troc2 = bs.montar_segredos(None, pub, "homelab.example", {**cache}, _resp_w)
_humanas = {c for c, t, h, d in bs.GENERATED if h}
assert _humanas | {"opnsense_admin_password"} <= {c for _d, c, _v in hum2}, hum2
for _d, c, v in hum2:
    assert re.fullmatch(r"[A-Za-z0-9]+", v), f"sugestao de {c} tem simbolo (nao passa no teclado ABNT da console)"
assert seg2["wifi_iot_ssid"] == "casa-iot" and seg2["wifi_main_ssid"] == "casa", seg2["wifi_iot_ssid"]
assert {"wifi_main_ssid", "wifi_main_password"} <= troc2
_v2 = yaml.safe_load(bs.render_vault("prod", _resp_w, seg2, pub))
assert _v2["wifi_iot_ssid"] == "casa-iot", "render_vault nao usou o SSID escolhido"
# existente + --senhas + Enter em tudo: nada muda
_ex = {**seg2}
_, _, troc3 = bs.montar_segredos(_ex, pub, "homelab.example", {**cache}, _resp_w, trocar=True)
assert not troc3, f"Enter deveria manter tudo, mudou: {troc3}"
# existente + --senhas + senha nova digitada: so ela muda
bs.perguntar_senha = lambda d, sug, **k: "NovaSenhaDoWifi2026" if "principal" in d else _enter(d, sug, **k)
seg4, _, troc4 = bs.montar_segredos(_ex, pub, "homelab.example", {**cache}, _resp_w, trocar=True)
assert troc4 == {"wifi_main_password"}, troc4
bs.perguntar_senha = _enter
print(f"  OK senhas de pessoa perguntadas ({len(hum2)}), sugestao digitavel, --senhas troca so o que mudou")

# 5c) vault existente e COMPLETADO: chave vazia/ausente entra, preenchida fica.
import subprocess as _sp, tempfile as _tf, shutil as _sh
if _sh.which("ansible-vault"):
    with _tf.TemporaryDirectory() as d:
        d = pathlib.Path(d)
        senha = d / "pass"; senha.write_text("teste\n")
        alvo = d / "vault.yml"
        _sp.run(["ansible-vault", "encrypt", "--vault-password-file", str(senha),
                 "--encrypt-vault-id", "default", "--output", str(alvo)],
                input="a: 'mantido'\nb: ''  # PENDENTE\n", text=True, check=True, cwd=d)
        bs.VAULT_PASS, bs.ANSIBLE, bs.REPO = senha, d, d
        bs.completar_vault(alvo, {"a": "mantido", "b": ""},
                           "a: 'NOVO'\nb: '$2b$x/y'\nc: 'Q+/='\nd: ''\n", False)
        out = _sp.run(["ansible-vault", "view", "--vault-password-file", str(senha), str(alvo)],
                      capture_output=True, text=True, check=True, cwd=d).stdout
        v = yaml.safe_load(out)
        # d: ausente no vault, entra mesmo vazia (opcional precisa existir)
        assert v == {"a": "mantido", "b": "$2b$x/y", "c": "Q+/=", "d": ""}, v
        assert "..." not in out, "marcador de fim de documento no meio do vault"
        assert oct(alvo.stat().st_mode)[-3:] == "600"
        # --senhas: chave PREENCHIDA so muda se estiver em `sobrescrever`
        bs.completar_vault(alvo, v, "a: 'TROCADA'\nb: 'outra'\n", False, {"a"})
        v2 = yaml.safe_load(_sp.run(["ansible-vault", "view", "--vault-password-file", str(senha), str(alvo)],
                                    capture_output=True, text=True, check=True, cwd=d).stdout)
        assert v2["a"] == "TROCADA" and v2["b"] == "$2b$x/y", v2
    print("  OK vault existente: vazio completado, preenchido preservado, 0600")
else:
    print("  – ansible-vault ausente, completar_vault pulado")

def test_vault_existente_preserva_hash_do_ntfy():
    """Hash já preenchido no vault nunca é trocado pelo completar; hash
    ausente ou vazio entra (mesma regra de toda chave, ver 5c)."""
    if not _sh.which("ansible-vault"):
        print("  – ansible-vault ausente, preservação do hash do ntfy pulada")
        return
    antes = (bs.VAULT_PASS, bs.ANSIBLE, bs.REPO)
    h_sentinela = "$2b$12$hash-existente-do-teste"
    try:
        with _tf.TemporaryDirectory() as d:
            d = pathlib.Path(d)
            senha = d / "pass"; senha.write_text("teste\n")
            alvo = d / "vault.yml"
            existente = {"ntfy_alertmanager_password_hash": h_sentinela,
                         "ntfy_celular_password_hash": ""}
            _sp.run(["ansible-vault", "encrypt", "--vault-password-file", str(senha),
                     "--encrypt-vault-id", "default", "--output", str(alvo)],
                    input=f"ntfy_alertmanager_password_hash: '{h_sentinela}'\n"
                          "ntfy_celular_password_hash: ''\n",
                    text=True, check=True, cwd=d)
            bs.VAULT_PASS, bs.ANSIBLE, bs.REPO = senha, d, d
            bs.completar_vault(alvo, existente, bs.render_vault("prod", resp, seg, pub), False)
            v = yaml.safe_load(_sp.run(
                ["ansible-vault", "view", "--vault-password-file", str(senha), str(alvo)],
                capture_output=True, text=True, check=True, cwd=d).stdout)
        assert v["ntfy_alertmanager_password_hash"] == h_sentinela, "completar trocou hash preenchido"
        assert v["ntfy_celular_password_hash"].startswith("$2"), "hash vazio não foi completado"
        assert v["ntfy_nut_password_hash"].startswith("$2"), "hash ausente não foi completado"
    finally:
        bs.VAULT_PASS, bs.ANSIBLE, bs.REPO = antes
    print("  OK vault existente: hash do ntfy preenchido preservado, vazio/ausente completado")


test_vault_existente_preserva_hash_do_ntfy()


def test_rotacao_senha_ntfy_troca_o_hash_junto():
    """`--senhas` troca a senha do celular: o hash gravado tem de ser o da NOVA
    senha, não o antigo. O montar_segredos marca o hash como trocado e o
    completar o sobrescreve."""
    import bcrypt
    if not _sh.which("ansible-vault"):
        print("  – ansible-vault ausente, rotação do hash do ntfy pulada")
        return
    antes = (bs.VAULT_PASS, bs.ANSIBLE, bs.REPO, bs.perguntar_senha)
    velha = "senha-antiga-do-celular-ntfy"
    nova = "SenhaNovaDoCelular-ntfy-2026"
    ex = {"ntfy_celular_password": velha,
          "ntfy_celular_password_hash": bcrypt.hashpw(velha.encode(), bcrypt.gensalt(4)).decode()}
    try:
        bs.perguntar_senha = lambda d, sug, **k: nova if "celular" in d else (None if k.get("atual") else sug)
        seg_r, _, troc = bs.montar_segredos(ex, pub, "homelab.example", {**cache}, resp, trocar=True)
        assert "ntfy_celular_password" in troc, troc
        assert "ntfy_celular_password_hash" in troc, f"hash não acompanha a senha trocada: {troc}"
        assert "ntfy_nut_password_hash" not in troc, troc
        with _tf.TemporaryDirectory() as d:
            d = pathlib.Path(d)
            senha = d / "pass"; senha.write_text("teste\n")
            alvo = d / "vault.yml"
            _sp.run(["ansible-vault", "encrypt", "--vault-password-file", str(senha),
                     "--encrypt-vault-id", "default", "--output", str(alvo)],
                    input="".join(f"{k}: '{v}'\n" for k, v in ex.items()), text=True, check=True, cwd=d)
            bs.VAULT_PASS, bs.ANSIBLE, bs.REPO = senha, d, d
            bs.completar_vault(alvo, ex, bs.render_vault("prod", resp, seg_r, pub), False, troc)
            v = yaml.safe_load(_sp.run(
                ["ansible-vault", "view", "--vault-password-file", str(senha), str(alvo)],
                capture_output=True, text=True, check=True, cwd=d).stdout)
        assert v["ntfy_celular_password"] == nova, "senha nova não foi gravada"
        assert bcrypt.checkpw(nova.encode(), v["ntfy_celular_password_hash"].encode()), \
            "hash gravado não é o da NOVA senha"
    finally:
        bs.VAULT_PASS, bs.ANSIBLE, bs.REPO, bs.perguntar_senha = antes
    print("  OK rotação por --senhas: hash do ntfy gravado é o da senha nova")


test_rotacao_senha_ntfy_troca_o_hash_junto()


# 6) o validador REAL do hosts.ini: ansible-inventory, nao configparser
import subprocess, tempfile, os, json, shutil
if shutil.which("ansible-inventory"):
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "hosts.ini")
        open(p, "w").write(ini)
        r = subprocess.run(["ansible-inventory", "-i", p, "--list"],
                           capture_output=True, text=True)
        assert r.returncode == 0, f"ansible-inventory REJEITOU:\n{r.stderr[:400]}"
        inv = json.loads(r.stdout)
        assert "homelab" in inv, "grupo homelab ausente"
        gv = inv["_meta"]["hostvars"]["node1"]
        assert gv.get("ntp_interno") == "true", f"ntp nao chegou ao host: {gv}"
        print(f"  OK ansible-inventory: aceito, grupos={sorted(k for k in inv if k!='_meta')}")
        print(f"     ntp_interno resolve em node1 = {gv['ntp_interno']}")

# 7) sem NTP interno, a linha sai COMENTADA -> so as publicas valem
        resp_sem = {**resp, "rede_atual": {**resp["rede_atual"], "ntp_interno": ""}}
        ini2 = bs.render_hosts("prod", resp_sem)
        assert "\n# ntp_interno=" in ini2, "sem NTP interno deveria sair comentado"
        assert "\nntp_interno=" not in ini2, "nao deveria definir a variavel"
        p2 = os.path.join(d, "h2.ini"); open(p2, "w").write(ini2)
        r2 = subprocess.run(["ansible-inventory", "-i", p2, "--list"], capture_output=True, text=True)
        assert r2.returncode == 0, f"inventario sem NTP rejeitado: {r2.stderr[:300]}"
        assert "ntp_interno" not in json.loads(r2.stdout)["_meta"]["hostvars"]["node1"]
        print("  OK sem NTP interno: variavel ausente, inventario valido")

# 8) as variaveis que 00-proxmox-setup.yml exige tem que CHEGAR ao host, nao
#    so aparecer no texto do arquivo. O playbook aborta sem as duas primeiras,
#    e um gateway ausente sai como string vazia no /etc/network/interfaces.
        for chave, esperado in (("proxmox_gateway_ip", "192.0.2.1"),
                                ("proxmox_backup_share", "backup")):
            assert gv.get(chave) == esperado, f"{chave} nao chegou ao host: {gv.get(chave)!r}"

        # A NIC de WAN e PER-HOST: so o no primario faz passthrough. Em
        # [all:vars] ela excluiria da bridge uma NIC homonima e EM USO no
        # secundario, sem erro nenhum — por isso o teste cobre os dois lados.
        hv = inv["_meta"]["hostvars"]
        assert hv["no-um"].get("proxmox_wan_interface") == "enp5s0", (
            f"WAN nao chegou ao no primario: {hv['no-um'].get('proxmox_wan_interface')!r}")
        assert "proxmox_wan_interface" not in gv, "WAN vazou para [all:vars]"

        # O id do storage de backup e PER-HOST: os dois nos registram o mesmo
        # share do NAS com nomes diferentes. Em [all:vars], o storage.cfg do
        # secundario sairia com o id do primario e o vzdump apontaria para um
        # storage inexistente ali.
        assert hv["no-um"].get("backup_storage") == "nas-bkp-1", hv["no-um"].get("backup_storage")
        assert hv["no-dois"].get("backup_storage") == "nas-bkp-2", hv["no-dois"].get("backup_storage")
        # Endereco PCI e PER-HOST, no no que tem o dispositivo: o
        # 00-proxmox-api-token.yml cria o mapping onde a variavel existe. Num
        # no errado, o mapping apontaria para o dispositivo de outro host.
        # O firewall e acessado pelo admin nomeado: o 1o apply desliga o login
        # de root, e um inventario com root nao entraria na 2a execucao.
        assert hv["opnsense"].get("ansible_user") == resp["dominio_admin_user"], hv["opnsense"]
        # NAS: imagem cloud do Debian, chave no usuario `debian`, root recusado
        assert hv["omv"].get("ansible_user") == "debian", hv["omv"]
        assert hv["no-um"].get("opnsense_wan_pci_id") == "0000:05:00.0", hv["no-um"]
        assert hv["no-um"].get("opnsense_wan2_pci_id") == "0000:04:00.0", hv["no-um"]
        assert "omv_hba_pci_id" not in hv["no-um"], "HBA do NAS vazou para o primario"
        assert hv["no-dois"].get("omv_hba_pci_id") == "0000:05:00.0", hv["no-dois"]
        assert "opnsense_wan_pci_id" not in hv["no-dois"], "WAN vazou para o secundario"
        assert "pci_id" not in tf, "endereco PCI voltou ao tfvars: o hostpci e por mapping"
        assert "backup_storage" not in gv, "id do storage vazou para [all:vars]"
        # Uma ocorrencia so, e na linha do primario. Duas significaria que ela
        # tambem foi parar no secundario, que nao faz passthrough.
        assert ini.count("proxmox_wan_interface=") == 1, "WAN deveria estar em UM host so"
        assert gv.get("backup_vmids") == [100, 200], (
            f"backup_vmids precisa chegar como LISTA, veio {gv.get('backup_vmids')!r}")
        print("  OK vars do Proxmox: gateway/storage/share globais, WAN e storage per-host, vmids como lista")

# 9) sem VMIDs declarados a linha sai COMENTADA — 06-backup.yml aborta, que e
#    melhor do que agendar vzdump contra o convidado errado.
        resp_sv = {**resp, "proxmox": {**resp["proxmox"], "backup_vmids": []}}
        ini3 = bs.render_hosts("prod", resp_sv)
        assert "\n# backup_vmids=" in ini3, "sem VMIDs deveria sair comentado"
        assert "\nbackup_vmids=" not in ini3, "nao deveria definir a variavel"
        print("  OK sem backup_vmids: linha comentada, nada definido")

# 10) [gpu] so em prod e so com `gpu:` nas respostas. Respostas antigas, sem a
#     chave, geram o hosts.ini byte a byte igual: a adocao sem estado compara o
#     texto, e um byte novo deixaria todo clone antigo em conflito.
        assert bs.render_hosts("prod", resp) == bs.render_hosts("prod", {**resp, "gpu": []})
        # Hash do hosts.ini deste fixture gerado por 2082329 (sem a data): um
        # byte novo sem `gpu:` quebra a adoção de clone antigo (ver 45c59c0).
        from hashlib import sha256 as _sha
        for _env in ("prod", "dev"):
            assert _sha(bs.sem_data(bs.render_hosts(_env, resp)).encode()).hexdigest()[:16] == \
                "daf4130698b757b7", f"{_env}: hosts.ini mudou sem gpu"
        assert "[gpu]" not in bs.render_hosts("prod", resp)
        resp_gpu = {**resp, "gpu": [{"nome": "gpu-um", "ip": "192.0.2.12", "usuario": "operador"}]}
        assert "[gpu]" not in bs.render_hosts("dev", resp_gpu), "dev nao recebe [gpu]"
        p4 = os.path.join(d, "h4.ini"); open(p4, "w").write(bs.render_hosts("prod", resp_gpu))
        r4 = subprocess.run(["ansible-inventory", "-i", p4, "--list"], capture_output=True, text=True)
        assert r4.returncode == 0, f"inventario com gpu rejeitado: {r4.stderr[:300]}"
        inv4 = json.loads(r4.stdout)
        assert inv4.get("gpu", {}).get("hosts") == ["gpu-um"], inv4.get("gpu")
        hv4 = inv4["_meta"]["hostvars"]["gpu-um"]
        assert hv4.get("ansible_host") == "192.0.2.12" and hv4.get("ansible_user") == "operador", hv4
        assert set(inv4["homelab"]["children"]) == {"homelab_managers", "homelab_workers"}, inv4["homelab"]
        sem_ip = {**resp, "gpu": [{"nome": "gpu-um", "ip": "", "usuario": "operador"}]}
        assert "# gpu-um ansible_host=<PREENCHER>" in bs.render_hosts("prod", sem_ip)
        for _ruim in ({"nome": "gpu-um"}, [{"ip": "192.0.2.12"}], "gpu-um"):
            try:
                bs.render_hosts("prod", {**resp, "gpu": _ruim})
                assert False, f"gpu malformado aceito: {_ruim!r}"
            except SystemExit:
                pass
        print("  OK [gpu]: so prod, fora de homelab, ausente sem respostas, comentado sem IP")
else:
    print("  – ansible-inventory ausente, pulado")

# O bootstrap não pode truncar saídas locais. Tudo criado daqui em diante é
# sintético, em um repositório temporário com HOME representado por outro caminho.
from contextlib import ExitStack, contextmanager, redirect_stderr, redirect_stdout
from hashlib import sha256
from stat import S_IMODE
from unittest.mock import patch

PROJETO = pathlib.Path(__file__).resolve().parents[2]
CANARIO = "canario-de-edicao.example"
PADRAO_EXEMPLO = "# Exemplo sintético\n".encode()
EDICOES = (
    f"\n[gpu]\nteste ansible_host=192.0.2.12 # {CANARIO}\n",
    f"\nblackbox_alvos: ['{CANARIO}']\n",
    f"\n[gpu]\nteste ansible_host=192.0.2.13 # {CANARIO}\n",
    f"\npve_exporter_targets: ['{CANARIO}']\n",
    f'\nlegacy_pci_id = "0000:06:00.0" # {CANARIO}\n',
    f"\nregra local%%{CANARIO}%%^\\.githooks/\n",
)
EXPORT = [("Serviço de fixture", "fixture_password", "segredo-da-fixture")]


def colocar(caminho, conteudo, modo=0o600):
    caminho.parent.mkdir(parents=True, exist_ok=True)
    caminho.write_bytes(conteudo.encode() if isinstance(conteudo, str) else conteudo)
    caminho.chmod(modo)


@contextmanager
def clone_bootstrap(*, respostas=True, par=True):
    with tempfile.TemporaryDirectory() as tmp, ExitStack() as pilha:
        raiz = pathlib.Path(tmp)
        repo = raiz / "repo"
        repo.mkdir()
        subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
        iac = repo / "IaC"
        ansible = iac / "ansible"
        ansible.mkdir(parents=True)
        tf = iac / "terraform" / "proxmox"
        caminhos = {
            "REPO": repo, "IAC": iac, "ANSIBLE": ansible, "TERRAFORM": tf,
            "ANSWERS": iac / "homelab.local.yml",
            "CREDENTIALS": iac / "bootstrap" / "CREDENCIAIS.local.txt",
            "VAULT_PASS": ansible / ".ansible_vault_pass",
            "SSH_KEY": raiz / "home" / ".ssh" / "homelab_ed25519",
            "STATE": iac / ".bootstrap-state.local.json",
        }
        for nome, caminho in caminhos.items():
            pilha.enter_context(patch.object(bs, nome, caminho, create=True))
        ignore = (PROJETO / ".gitignore").read_text()
        colocar(repo / ".gitignore", ignore + "\nIaC/.bootstrap-state.local.json\n")
        colocar(repo / ".githooks" / "secret-patterns.local.txt.example", PADRAO_EXEMPLO)
        saidas = [alvo for env in bs.ENVS for alvo in (
            ansible / "inventories" / env / "hosts.ini",
            ansible / "inventories" / env / "group_vars" / "all" / "99-local.yml",
        )] + [tf / "terraform.tfvars", repo / ".githooks" / "secret-patterns.local.txt"]
        vaults = [ansible / "inventories" / env / "group_vars" / "all" / "vault.yml" for env in bs.ENVS]
        privada = caminhos["SSH_KEY"]
        publica = privada.with_suffix(".pub")
        if respostas:
            colocar(bs.ANSWERS, yaml.safe_dump(resp))
        if par:
            colocar(privada, "chave privada sintética")
            colocar(publica, pub + "\n", 0o644)
        novas = pilha.enter_context(patch.object(bs, "perguntar_respostas", return_value=yaml.safe_dump(resp)))
        montar = pilha.enter_context(patch.object(bs, "montar_segredos", return_value=(seg, EXPORT, set())))
        pilha.enter_context(patch.object(bs, "bcrypt_hash", return_value="$2b$hash-sintetico"))
        pilha.enter_context(patch.object(bs, "preflight"))
        pilha.enter_context(patch.object(bs, "confirm", return_value=False))

        def rodar(*args, codigo=0, canario=CANARIO):
            stdout, stderr = io.StringIO(), io.StringIO()
            with patch.object(sys, "argv", ["bootstrap.py", *args]), redirect_stdout(stdout), redirect_stderr(stderr):
                try:
                    bs.main()
                    retorno = 0
                except SystemExit as exc:
                    retorno = exc.code
            texto = stdout.getvalue() + stderr.getvalue()
            assert retorno == codigo, f"retorno {retorno}, esperado {codigo} para {args}"
            assert canario not in texto and EXPORT[0][2] not in texto, "bootstrap exibiu conteúdo local"
            return texto

        def sentinelas():
            fotografias = {}
            for caminho in [bs.ANSWERS, bs.STATE, bs.VAULT_PASS, bs.CREDENTIALS, privada, publica, *saidas, *vaults]:
                if caminho.is_symlink():
                    fotografias[caminho] = (str(caminho.readlink()), S_IMODE(caminho.lstat().st_mode))
                elif caminho.is_file():
                    fotografias[caminho] = (sha256(caminho.read_bytes()).hexdigest(), S_IMODE(caminho.stat().st_mode))
                elif caminho.exists():
                    fotografias[caminho] = S_IMODE(caminho.stat().st_mode)
            return fotografias

        yield rodar, novas, montar, saidas, vaults, privada, publica, sentinelas


def legado(saidas, *, data_antiga=False):
    rendidos = [parte for env in bs.ENVS for parte in (bs.render_hosts(env, resp), bs.render_local_all(resp))]
    rendidos += [bs.render_tfvars(resp, seg, pub), bs.render_patterns(resp)]
    for caminho, texto in zip(saidas, rendidos):
        if data_antiga:
            texto = re.sub(r"(em )\d{4}-\d{2}-\d{2}", r"\g<1>2000-01-01", texto, count=1)
        colocar(caminho, texto, 0o640)


def test_seis_conflitos():
    for argumento in ([], ["--senhas"], ["--reconfigure"], ["--dry-run"],
                      ["--dry-run", "--reconfigure"], ["--dry-run", "--senhas"]):
        for pos, edicao in enumerate(EDICOES):
            with clone_bootstrap() as (rodar, _, _, saidas, _, _, _, sentinelas):
                legado(saidas)
                alvo = saidas[pos]
                with alvo.open("a") as arq:
                    arq.write(edicao)
                antes = sentinelas()
                texto = rodar(*argumento, codigo=1)
                assert str(alvo.relative_to(bs.REPO)) in texto, "conflito sem caminho"
                assert sentinelas() == antes, "o conflito alterou o clone"


def test_migracao_e_regeneracao():
    with clone_bootstrap() as (rodar, novas, _, saidas, _, _, _, sentinelas):
        legado(saidas, data_antiga=True)
        antes = sentinelas()
        rodar()
        depois = sentinelas()
        assert all(antes[caminho] == depois[caminho] for caminho in saidas), "adoção alterou bytes ou modos"
        hashes = json.loads(bs.STATE.read_bytes())
        assert hashes == {str(p.relative_to(bs.REPO)): depois[p][0] for p in saidas}
        assert depois[bs.STATE][1] == 0o600
        rodar()
        assert sentinelas() == depois, "repetição reescreveu arquivos"
        for pos, edicao in enumerate(EDICOES):
            fotografia = sentinelas()
            with saidas[pos].open("a") as arq:
                arq.write(edicao)
            editado = sentinelas()
            texto = rodar(codigo=1)
            assert str(saidas[pos].relative_to(bs.REPO)) in texto and sentinelas() == editado
            colocar(saidas[pos], saidas[pos].read_bytes()[:-len(edicao.encode())], fotografia[saidas[pos]][1])
        colocar(bs.ANSWERS, yaml.safe_dump({**resp, "ssh_user": "operador-teste"}))
        rodar()
        assert "system_user: 'operador-teste'" in saidas[1].read_text()
        novas.return_value = yaml.safe_dump({**resp, "ssh_user": "operador-novo", "dominio": "outro.example"})
        rodar("--reconfigure")
        assert "system_user: 'operador-novo'" in saidas[1].read_text()
        assert "outro\\.example" in saidas[-1].read_text()


def test_pre_voo_configuracao():
    with clone_bootstrap() as (rodar, _, _, saidas, _, _, _, sentinelas):
        legado(saidas)
        for pos in (0, 5):
            colocar(saidas[pos], saidas[pos].read_text() + EDICOES[pos])
        antes = sentinelas()
        texto = rodar("--dry-run", codigo=1)
        assert all(str(saidas[pos].relative_to(bs.REPO)) in texto for pos in (0, 5))
        assert sentinelas() == antes
    for situacao in ("sem respostas", "sem chave", "estado inválido", "saída symlink", "saída diretório"):
        with clone_bootstrap(respostas=situacao != "sem respostas", par=situacao != "sem chave") as (
            rodar, novas, _, saidas, _, _, _, sentinelas
        ):
            legado(saidas)
            if situacao == "sem respostas":
                novas.return_value = yaml.safe_dump({**resp, "ssh_user": "outro"})
            elif situacao == "estado inválido":
                colocar(bs.STATE, '"inválido"')
            elif situacao.startswith("saída"):
                saidas[0].unlink()
                if situacao == "saída symlink":
                    saidas[0].symlink_to(saidas[0].with_name("pendente"))
                else:
                    saidas[0].mkdir()
            antes = sentinelas()
            texto = rodar(codigo=1)
            caminho = {"sem respostas": saidas[0], "sem chave": saidas[4],
                       "estado inválido": bs.STATE}.get(situacao, saidas[0])
            assert str(caminho.relative_to(bs.REPO)) in texto
            assert sentinelas() == antes, situacao


def test_instalacao_e_padrao_inicial():
    with clone_bootstrap(respostas=False, par=False) as (rodar, _, montar, saidas, *_resto):
        colocar(saidas[-1], PADRAO_EXEMPLO + EDICOES[-1].encode())
        with patch.object(bs, "confirm", return_value=False) as confirma:
            texto = rodar("--dry-run", "--reconfigure", "--senhas", codigo=1)
            assert str(saidas[-1].relative_to(bs.REPO)) in texto
            rodar(codigo=1)
            confirma.assert_not_called()
        colocar(saidas[-1], PADRAO_EXEMPLO)
        antes = _resto[-1]()
        texto = rodar("--dry-run", "--reconfigure", "--senhas")
        assert "ssh" in texto.lower() and all(str(p.relative_to(bs.REPO)) in texto for p in saidas)
        montar.assert_not_called()
        assert antes == _resto[-1]()
        rodar()
        assert all(p.is_file() for p in saidas)
        assert _resto[1].is_file() and _resto[2].is_file()


def test_pre_voo_vault_e_ignorados():
    for situacao in ("vault sem senha", "vault indecifrável", "symlink pendente",
                     "par só privado", "par só público", "não ignorado", "temporário não ignorado"):
        with clone_bootstrap(par=False) as (rodar, _, _, saidas, vaults, privada, publica, sentinelas):
            if situacao.startswith("vault"):
                colocar(vaults[1], CANARIO)
                if situacao == "vault indecifrável":
                    colocar(bs.VAULT_PASS, "senha-da-fixture")
                caminho = vaults[1]
            elif situacao == "symlink pendente":
                bs.VAULT_PASS.symlink_to(bs.VAULT_PASS.with_name("ausente"))
                caminho = bs.VAULT_PASS
            elif situacao.startswith("par"):
                caminho = privada if situacao == "par só privado" else publica
                colocar(caminho, CANARIO)
            elif situacao == "temporário não ignorado":
                ignore = (bs.REPO / ".gitignore").read_text()
                assert "*.bootstrap.tmp\n" in ignore
                colocar(bs.REPO / ".gitignore", ignore.replace("*.bootstrap.tmp\n", ""))
                caminho = bs.VAULT_PASS
            else:
                colocar(bs.REPO / ".gitignore", (bs.REPO / ".gitignore").read_text() + "!**/99-local.yml\n")
                caminho = saidas[1]
            antes = sentinelas()
            with patch.object(bs, "confirm", return_value=False) as confirma:
                texto = rodar(codigo=1)
                assert str(caminho.relative_to(bs.REPO) if caminho.is_relative_to(bs.REPO) else caminho) in texto
                confirma.assert_not_called()
            assert sentinelas() == antes


def test_vault_e_export_existentes():
    with clone_bootstrap() as (rodar, _, montar, _, vaults, _, _, sentinelas):
        senha = bs.IAC / "senha.fixture"
        colocar(senha, "senha-da-fixture\n", 0o640)
        bs.VAULT_PASS.symlink_to(senha)
        rodar()
        antes = sentinelas()
        for destino in vaults:
            assert destino.read_bytes().startswith(b"$ANSIBLE_VAULT;")
            r = subprocess.run(["ansible-vault", "view", "--vault-password-file", str(senha), str(destino)],
                               capture_output=True, text=True, cwd=bs.ANSIBLE, check=True)
            assert yaml.safe_load(r.stdout)["grafana_admin_password"]
        rodar()
        assert sentinelas() == antes
        assert senha.read_text() == "senha-da-fixture\n" and S_IMODE(senha.stat().st_mode) == 0o640
        montar.return_value = (seg, [("Serviço de fixture", "fixture_password", CANARIO)],
                              {"grafana_admin_password"})
        texto = rodar("--senhas", "--reconfigure", codigo=1)
        assert str(bs.CREDENTIALS.relative_to(bs.REPO)) in texto
        assert sentinelas() == antes


def test_cifra_falha_sem_publicar():
    with clone_bootstrap(respostas=False) as (rodar, _, _, _, _, _, _, sentinelas):
        antes = sentinelas()
        run = subprocess.run

        def falhar(cmd, **kwargs):
            if cmd[:2] == ["ansible-vault", "encrypt"]:
                assert "input" in kwargs and "--output" in cmd
                return subprocess.CompletedProcess(cmd, 1, "", CANARIO)
            return run(cmd, **kwargs)

        with patch.object(bs.subprocess, "run", side_effect=falhar):
            rodar(codigo=1)
        assert sentinelas() == antes
        arquivos = [p for p in bs.IAC.rglob("*") if p.is_file()]
        assert arquivos == [], "cifra falha deixou temporário ou conteúdo em claro"


def test_atomicidade_retry_e_lock():
    import fcntl

    for ponto in ("primeiro rename", "após respostas", "entre inventários"):
        with clone_bootstrap() as (rodar, novas, _, saidas, vaults, _, _, sentinelas):
            legado(saidas, data_antiga=True)
            novas.return_value = yaml.safe_dump({**resp, "ssh_user": "operador-novo"})
            antes = sentinelas()
            alvo = {"primeiro rename": bs.STATE, "após respostas": vaults[0],
                    "entre inventários": saidas[2]}[ponto]
            replace = os.replace

            def interromper(origem, destino):
                if destino == alvo:
                    raise OSError("falha de escrita " + CANARIO)
                return replace(origem, destino)

            with patch.object(bs.os, "replace", side_effect=interromper):
                rodar("--reconfigure", codigo=1)
            assert not [p for p in bs.IAC.rglob("*") if p.name.endswith(".tmp")]
            depois = sentinelas()
            if ponto == "primeiro rename":
                assert depois == antes
            if ponto == "após respostas":
                assert bs.STATE in depois and depois[bs.ANSWERS] != antes[bs.ANSWERS]
                assert all(antes[caminho] == depois[caminho] for caminho in saidas)
            if ponto == "entre inventários":
                assert depois[saidas[0]] != antes[saidas[0]] and depois[saidas[2]] == antes[saidas[2]]
            rodar(*(["--reconfigure"] if ponto == "primeiro rename" else []))
            assert "system_user: 'operador-novo'" in saidas[3].read_text()
            depois = sentinelas()
            fd = os.open(bs.REPO, os.O_RDONLY)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                texto = rodar(codigo=1)
                assert "bootstrap" in texto.lower()
                assert sentinelas() == depois
            finally:
                os.close(fd)


def test_sinal_limpa_temporarios():
    import signal

    with clone_bootstrap(respostas=False) as (rodar, *_resto):
        replace = os.replace

        def matar(origem, destino):
            os.kill(os.getpid(), signal.SIGTERM)
            return replace(origem, destino)

        with patch.object(bs.os, "replace", side_effect=matar):
            rodar(codigo=128 + signal.SIGTERM)
        assert not [p for p in bs.REPO.rglob("*.tmp")], "SIGTERM deixou temporário"
        assert signal.getsignal(signal.SIGTERM) == signal.SIG_DFL


def test_senhas_com_enter_preserva_dev():
    # --senhas com Enter em tudo: dev guarda senhas próprias (render_vault) e o
    # valor que prod escolheu não pode ser gravado nele como troca.
    real = bs.montar_segredos
    with clone_bootstrap() as (rodar, _, montar, _, vaults, _, _, sentinelas), \
            patch.object(bs, "bcrypt_hash", side_effect=lambda senha: "$2b$" + sha256(senha.encode()).hexdigest()[:24]):
        # Hash que depende da senha: um hash trocado sem a senha também acusa.
        montar.side_effect = real
        root = lambda label, obrigatorio=True: "RootSintetico2026" if label in ("Senha de root do OPNsense", "Repita") else ""
        with patch.object(bs, "ask_secret", side_effect=root), patch.object(bs, "cert_autoassinado", return_value=("crt", "key")):
            rodar()
        antes = sentinelas()
        rodar("--senhas")
        depois = sentinelas()
        assert depois[vaults[1]] == antes[vaults[1]], "--senhas com Enter reescreveu o vault de dev"
        assert depois[vaults[0]] == antes[vaults[0]], "--senhas com Enter reescreveu o vault de prod"


def test_revalidacao_e_par_exclusivo():
    with clone_bootstrap() as (rodar, _, montar, saidas, *_resto):
        legado(saidas, data_antiga=True)
        rodar()
        colocar(bs.ANSWERS, yaml.safe_dump({**resp, "ssh_user": "operador-teste"}))

        def editar(*args, **kwargs):
            colocar(saidas[2], saidas[2].read_text() + EDICOES[2])
            return seg, EXPORT, set()

        montar.side_effect = editar
        texto = rodar(codigo=1)
        assert str(saidas[2].relative_to(bs.REPO)) in texto
        assert CANARIO in saidas[2].read_text(), "edição concorrente sobrescrita"
    with clone_bootstrap(par=False) as (rodar, _, montar, _, _, privada, _, _):
        def criar_chave(*args, **kwargs):
            colocar(privada, CANARIO)
            return seg, EXPORT, set()

        montar.side_effect = criar_chave
        rodar(codigo=1)
        assert privada.read_text() == CANARIO, "par gerado sobrescreveu chave existente"


for teste in (test_seis_conflitos, test_migracao_e_regeneracao, test_pre_voo_configuracao,
              test_instalacao_e_padrao_inicial, test_pre_voo_vault_e_ignorados, test_vault_e_export_existentes,
              test_cifra_falha_sem_publicar, test_atomicidade_retry_e_lock, test_sinal_limpa_temporarios, test_senhas_com_enter_preserva_dev,
              test_revalidacao_e_par_exclusivo):
    teste()
    print(f"  OK {teste.__name__}")


# --reconfigure: o arquivo antigo é a sugestão de cada pergunta, e o que o
# questionário não pergunta passa do antigo para o novo. Antes, tudo o que não
# era pergunta voltava ao padrão do template (a seção gpu:, os PCI ids...).
from datetime import date as _date
from unittest.mock import Mock, call

TEMPLATE = bs.ANSWERS_TEMPLATE.read_text()
ANTIGO = """\
dominio: lab.example
admin_user: fwadmin
email_alerta: ops@lab.example
ssh_user: operador
outros_hostnames:
  - nas-um
  - fw-um
gpu:
  - nome: gpu-um
    ip: 192.0.2.12
    usuario: operador
wifi:
  main: casa
  iot: casa-iot
  media: casa-tv
  guest: casa-vis
rede_atual:
  gateway: 192.0.2.1
  ntp_interno: 192.0.2.1
  manager: 192.0.2.10
  worker:
  hypervisor1: 192.0.2.5
  hypervisor2: 192.0.2.6
  omv: 192.0.2.15
  opnsense: 192.0.2.2
  openwrt: ''
  dev: 192.0.2.20
nos:
  primario:
    nome: no-um
  secundario:
    nome: no-dois
opnsense_wan_pci_id: "0000:09:00.0"
opnsense_wan2_pci_id: ""
omv_hba_pci_id: "0000:0b:00.0"
proxmox:
  backup_storage_primario: bkp-1
  backup_storage_secundario: bkp-2
  backup_share: copias
  backup_vmids: [100, 200]
  wan_interface: enp5s0
  nova_do_operador: 7
rede_alvo:
  cidr: 22
  gateway: 198.51.100.1
  manager: 198.51.100.10
  worker: 198.51.100.11
  omv: 198.51.100.15
  dev: 198.51.100.20
chave_do_operador:
  a: [1, 2]
"""
ANTIGO_INLINE = (ANTIGO.replace("outros_hostnames:\n  - nas-um\n  - fw-um\n", "outros_hostnames: [nas-um, fw-um]\n")
                 .replace("gpu:\n  - nome: gpu-um\n    ip: 192.0.2.12\n    usuario: operador\n",
                          "gpu: [{nome: gpu-um, ip: 192.0.2.12, usuario: operador}]\n"))
ANTIGO_SEM_NTP = ANTIGO.replace("  ntp_interno: 192.0.2.1\n", "  ntp_interno:\n")
# Extras em profundidades diferentes que caem no mesmo ponto de inserção.
ANTIGO_EXTRAS = (ANTIGO.replace("nos:\n", "nos:\n  extra_nos: x\n")
                 .replace("    nome: no-dois\n", "    nome: no-dois\n    extra_sec: y\n")
                 .replace("rede_alvo:\n", "extra_no_meio:\n  b: 1\nrede_alvo:\n")
                 .replace("  dev: 198.51.100.20\n", "  dev: 198.51.100.20\n  extra_alvo: 9\n"))
assert ANTIGO_INLINE != ANTIGO and ANTIGO_SEM_NTP != ANTIGO and ANTIGO_EXTRAS.count("extra_") == 4


def _folhas(no, caminho=()):
    if isinstance(no, dict) and no:
        for k, v in no.items():
            yield from _folhas(v, caminho + (k,))
    else:
        yield caminho, no


def _em(dados, caminho):
    for c in caminho:
        dados = dados[c]
    return dados


# Folha FIXA é a que o template não pergunta: valor sem @@...@@ na linha.
FIXAS = {c: v for c, v in _folhas(yaml.safe_load(re.sub(r"@@\w+@@", "PH", TEMPLATE))) if "PH" not in str(v)}
assert ("gpu",) in FIXAS and ("proxmox", "backup_vmids") in FIXAS and ("rede_alvo", "cidr") in FIXAS


def _enter(rotulo, default="", *, obrigatorio=True):
    assert default or not obrigatorio, f"obrigatória sem sugestão: {rotulo}"
    return default


def _reconfigurar(antigo, ask=_enter, confirm=None):
    confirm = confirm or Mock(side_effect=lambda rotulo, *, default=True: default)
    with patch.object(bs, "ask", ask), patch.object(bs, "confirm", confirm), redirect_stdout(io.StringIO()):
        return bs.perguntar_respostas(antigo), confirm


def _yamllint(texto):
    if not shutil.which("yamllint"):
        return
    r = subprocess.run(["yamllint", "-c", str(PROJETO / ".yamllint"), "-f", "parsable", "-"],
                       input=texto, capture_output=True, text=True)
    assert r.returncode == 0 and "[error]" not in r.stdout, r.stdout


def test_reconfigure_preserva_com_enter():
    antigo = yaml.safe_load(ANTIGO)
    iguais = [c for c, v in FIXAS.items() if _em(antigo, c) == v]
    assert not iguais, f"fixture com valor padrão em chave não perguntada: {iguais}"
    comentarios = [l for l in TEMPLATE.splitlines() if l.lstrip().startswith("#") and "@@" not in l]
    for texto in (ANTIGO, ANTIGO_INLINE, ANTIGO_SEM_NTP, ANTIGO_EXTRAS):
        novo, confirm = _reconfigurar(yaml.safe_load(texto))
        dados = yaml.safe_load(novo)
        perdidas = [c for c, v in _folhas(yaml.safe_load(texto)) if c not in dict(_folhas(dados)) or _em(dados, c) != v]
        assert dados == yaml.safe_load(texto), f"--reconfigure perdeu/alterou: {perdidas}"
        linhas = novo.splitlines()
        assert all(l in linhas for l in comentarios), "comentário do template sumiu"
        _yamllint(novo)
        padrao_ntp = texto is not ANTIGO_SEM_NTP
        assert confirm.call_args.kwargs["default"] is padrao_ntp, confirm.call_args
    assert "opnsense_wan_pci_id=0000:09:00.0" in bs.render_hosts("prod", bs.respostas_de(_reconfigurar(antigo)[0]))


def test_reconfigure_resposta_alterada():
    trocas = {"Domínio": "outro.example", "Prefixo": "203.0"}
    def ask(rotulo, default="", *, obrigatorio=True):
        return next((v for k, v in trocas.items() if rotulo.startswith(k)), default)
    novo, _ = _reconfigurar(yaml.safe_load(ANTIGO), ask, Mock(return_value=False))
    dados, antigo = yaml.safe_load(novo), yaml.safe_load(ANTIGO)
    assert dados["dominio"] == "outro.example"
    assert dados["rede_alvo"] == {**antigo["rede_alvo"], "gateway": "203.0.20.1", "manager": "203.0.20.10",
                                  "worker": "203.0.20.11", "omv": "203.0.20.15", "dev": "203.0.20.20"}
    assert dados["rede_atual"]["ntp_interno"] is None
    assert dados == {**antigo, "dominio": "outro.example", "rede_alvo": dados["rede_alvo"],
                     "rede_atual": {**antigo["rede_atual"], "ntp_interno": None}}
    _yamllint(novo)


def test_primeira_execucao_inalterada():
    p = "192.168"  # prefixo padrão do questionário; os IPs de hoje sugeridos derivam dele
    valores = {"DOMINIO": "z", "ADMIN_USER": "netadmin", "ADMIN_EMAIL": "z", "SSH_USER": "z",
               "ALVO_PREFIXO": p, "ATUAL_GATEWAY": "z", "ATUAL_MANAGER": f"{p}.20.10",
               "ATUAL_WORKER": f"{p}.20.11", "ATUAL_HV1": "z", "ATUAL_HV2": "z",
               "ATUAL_OMV": f"{p}.20.15", "ATUAL_OPNSENSE": "z", "ATUAL_OPENWRT": "z",
               "ATUAL_DEV": f"{p}.20.20", "ATUAL_NTP": "sim", "HV1_NOME": "z", "HV2_NOME": "z",
               "BACKUP_STORAGE_1": "nas-backup", "BACKUP_STORAGE_2": "nas-backup", "BACKUP_SHARE": "backup",
               "WAN_IFACE": "z", "DATA": "2000-01-02"}
    esperado = re.sub(r"@@(\w+)@@", lambda m: valores[m[1]], TEMPLATE)
    esperado = "\n".join(l.rstrip() for l in esperado.splitlines()) + "\n"
    with patch.object(bs, "date", Mock(today=Mock(return_value=_date(2000, 1, 2)))):
        novo, _ = _reconfigurar(None, lambda rotulo, default="", **k: default or "z")
    assert novo == esperado


def test_reconfigure_recebe_o_arquivo_antigo():
    with clone_bootstrap() as (rodar, novas, *_resto):
        # Sem dominio_admin_user/alerta_email: o que vai é o arquivo, não o
        # respostas_de dele (os setdefault virariam chave nova no arquivo).
        colocar(bs.ANSWERS, ANTIGO)
        rodar("--dry-run", "--reconfigure")
        assert novas.call_args == call(yaml.safe_load(ANTIGO)), novas.call_args
    with clone_bootstrap(respostas=False) as (rodar, novas, *_resto):
        rodar("--dry-run")
        assert novas.call_args == call(None), novas.call_args


def test_reconfigure_resposta_digitada_vale():
    # Sugestão que não é o valor atual: a resposta digitada igual a ela não
    # pode ser lida como Enter e devolver o valor antigo.
    for desligado in ("false", "no", "''"):
        antigo = yaml.safe_load(ANTIGO.replace("  ntp_interno: 192.0.2.1\n", f"  ntp_interno: {desligado}\n"))
        novo, confirm = _reconfigurar(antigo, confirm=Mock(return_value=True))
        assert confirm.call_args.kwargs["default"] is False, (desligado, confirm.call_args)
        assert yaml.safe_load(novo)["rede_atual"]["ntp_interno"] == "sim", desligado
    p = "192.168"  # o padrão do questionário, digitado
    def ask(rotulo, default="", *, obrigatorio=True):
        return p if rotulo.startswith("Prefixo") else default
    novo, _ = _reconfigurar(yaml.safe_load(ANTIGO), ask)
    assert yaml.safe_load(novo)["rede_alvo"]["gateway"] == f"{p}.20.1"


def test_reconfigure_chave_removida_fica_ausente():
    # Chave fixa do template que o operador tirou não volta com o valor de
    # exemplo: ausente, o PCI id não passa dispositivo nenhum; o exemplo passaria o errado.
    wifi = "wifi:\n  main: casa\n  iot: casa-iot\n  media: casa-tv\n  guest: casa-vis\n"
    sem = (ANTIGO.replace('omv_hba_pci_id: "0000:0b:00.0"\n', "").replace(wifi, "")
           .replace("  backup_vmids: [100, 200]\n", ""))
    assert sem.count("\n") == ANTIGO.count("\n") - 7
    novo, _ = _reconfigurar(yaml.safe_load(sem))
    assert yaml.safe_load(novo) == yaml.safe_load(sem)
    _yamllint(novo)
    assert "omv_hba_pci_id" not in bs.render_hosts("prod", bs.respostas_de(novo))
    # Seção vazia, só com chave extra, e texto de várias linhas com linhas em branco.
    for troca in ("wifi: {}\n", "wifi:\n  extra_wifi: 1\n", "wifi:\n  main: \"l1\\n\\n\\nl4\"\n"):
        texto = ANTIGO.replace(wifi, troca)
        assert texto != ANTIGO
        novo, _ = _reconfigurar(yaml.safe_load(texto))
        assert yaml.safe_load(novo) == yaml.safe_load(texto), troca
        if "l1" not in troca:  # o PyYAML dobra texto multilinha com linhas em branco
            _yamllint(novo)


def test_reconfigure_pergunta_ausente_do_arquivo():
    # Chave perguntada que o arquivo antigo não tem continua no novo, com a
    # resposta. Gateway-alvo fora do formato e linha de rede_alvo faltando: o
    # prefixo vazio deixaria '.20.11', então a pergunta é obrigatória.
    texto = ANTIGO.replace("  worker: 198.51.100.11\n", "").replace("  openwrt: ''\n", "")
    assert texto.count("\n") == ANTIGO.count("\n") - 2
    def ask(rotulo, default="", *, obrigatorio=True):
        if rotulo.startswith("Prefixo"):
            assert obrigatorio and not default, (default, obrigatorio)
            return "203.0"
        return default
    dados = yaml.safe_load(_reconfigurar(yaml.safe_load(texto), ask)[0])
    assert dados["rede_alvo"]["worker"] == "203.0.20.11" and dados["rede_alvo"]["gateway"] == "203.0.20.1"
    assert "openwrt" in dados["rede_atual"]
    # Sem gateway no arquivo, a sugestão é só o padrão: Enter vale para a rede_alvo inteira.
    p = "192.168"
    dados = yaml.safe_load(_reconfigurar(yaml.safe_load(ANTIGO.replace("  gateway: 198.51.100.1\n", "")))[0])
    assert dados["rede_alvo"]["manager"] == f"{p}.20.10", dados["rede_alvo"]


for teste in (test_primeira_execucao_inalterada, test_reconfigure_preserva_com_enter,
              test_reconfigure_resposta_alterada, test_reconfigure_recebe_o_arquivo_antigo,
              test_reconfigure_resposta_digitada_vale, test_reconfigure_chave_removida_fica_ausente,
              test_reconfigure_pergunta_ausente_do_arquivo):
    teste()
    print(f"  OK {teste.__name__}")
