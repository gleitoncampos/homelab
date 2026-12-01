# `IaC/bootstrap/` — pré-requisitos do Ansible e do Terraform

Gera as **entradas** que as duas ferramentas consomem: vault cifrado,
inventário, `terraform.tfvars`, chave SSH e os padrões do gate. Não provisiona
nada, não instala pacote, não configura host.

```bash
make bootstrap                 # primeira vez: pergunta e gera
make bootstrap ARGS=--dry-run   # faz o pré-voo sem gravar
```

## Por que existe

O mesmo valor era pedido em vários arquivos. O gateway vivia em **três**
(`swarm_gateway` no Terraform, `mgmt_gateway_ip` no inventário, e o plano de
VLANs); a chave SSH pública em dois; hostname e domínio, além disso, alimentam
`secret-patterns.local.txt`. Cada duplicata é uma chance de divergência
silenciosa — e divergência entre inventário e tfvars não dá erro, dá
comportamento errado.

Aqui as respostas ficam em **um** arquivo e se espalham.

```
IaC/homelab.local.yml  ──┬──▶  IaC/ansible/inventories/{prod,dev}/hosts.ini
   (fonte única,         ├──▶  IaC/ansible/inventories/{prod,dev}/group_vars/all/99-local.yml
    gitignorada)         ├──▶  IaC/ansible/inventories/{prod,dev}/group_vars/all/vault.yml (cifrado)
                        ├──▶  IaC/terraform/proxmox/terraform.tfvars
                         └──▶  .githooks/secret-patterns.local.txt
```

## Como regenerar e reconciliar alterações locais

O bootstrap registra em `IaC/.bootstrap-state.local.json` os caminhos e hashes
SHA-256 das seis saídas de configuração. O arquivo é gitignorado e tem modo
`0600`. Para alterar uma saída gerada, edite `IaC/homelab.local.yml` e rode o
bootstrap de novo. `--reconfigure` refaz o questionário.

Nem todo dado local é saída do bootstrap. Onde editar cada um:

| dado | onde | como passa a valer |
|---|---|---|
| host de GPU (grupo `[gpu]` de prod) | seção `gpu:` de `IaC/homelab.local.yml` | `make bootstrap`, depois o `08-gpu-host.yml` |
| alvos do blackbox e status pages | `IaC/ansible/inventories/prod/group_vars/all/90-monitoracao.local.yml` | `03-stack-monitoring.yml`, sem bootstrap |

O `90-monitoracao.local.yml` é gitignorado e o bootstrap nunca o lê nem o
escreve. Edição direta no `hosts.ini` ou no `99-local.yml` faz o bootstrap
parar com conflito. `--reconfigure` sugere em cada pergunta o valor atual
(Enter mantém) e leva do arquivo antigo tudo o que o questionário não pergunta,
como `gpu:`, `wifi:` e os PCI ids; chave dessas que não está no arquivo (tirada,
ou de versão anterior do template) continua fora.

Na primeira execução sem o estado, o bootstrap adota saídas que consegue
reproduzir com as respostas e a chave pública. A cópia intacta de
`.githooks/secret-patterns.local.txt.example` criada por `make hooks` também
pode ser inicializada. Faça o pré-voo antes de editar as respostas de um clone
antigo, para identificar saídas que dependem da configuração anterior.

Se uma saída contém edição manual ou não pode ser reconhecida, o bootstrap
lista os caminhos em conflito e interrompe a execução antes de gravar. Faça
backup dos arquivos indicados em local protegido. Leve às respostas os ajustes
que elas suportam, e preserve os demais no backup. Se decidir regenerar uma
saída, mova o arquivo em conflito para fora do caminho de geração e repita o
pré-voo. Reaplique os ajustes necessários depois de conferir o arquivo gerado.
Reaplicar uma edição direta mantém aquela saída sujeita a conflito na próxima
execução.

```bash
make bootstrap ARGS=--dry-run
```

O pré-voo também vale com `--reconfigure` ou `--senhas` e mostra caminhos em
conflito sem exibir seu conteúdo. Um estado inválido ou ilegível bloqueia a
escrita. Preserve-o antes de recuperar o último estado válido ou fazer a
adoção novamente.

## As duas redes

⚠️ O bootstrap pergunta **dois** conjuntos de endereços, e não é redundância:

| onde | quais IPs | por quê |
|---|---|---|
| `hosts.ini` | os de **hoje** | é por eles que o Ansible alcança os hosts |
| `terraform.tfvars`, plano de VLANs | os **alvo** | o Terraform *cria* as VMs, já no lugar certo |

Enquanto a migração de rede não acontece, é esperado que sejam diferentes.
Confundir os dois produz timeout de SSH, cujo sintoma não diz nada sobre a causa.

## Como os segredos são tratados

As 22 chaves de segredo tratadas pelo `bootstrap.py` não são todas do mesmo
tipo, e é isso que decide o comportamento. Todas as 22 vão para o
`group_vars/all/vault.yml` gerado, e **nenhuma delas vai para o
`terraform.tfvars`** — o Terraform não lê o vault, e o que ele precisa de
credencial chega por outro caminho.

⚠️ Os quatro tokens de API do Proxmox — dois por hipervisor, porque os dois são
independentes e não há cluster entre eles — **não passam mais por aqui**. Quem
os cria e os escreve é `playbooks/00-proxmox-api-token.yml`, em
`tokens.auto.tfvars`, que o Terraform carrega sozinho pelo sufixo
`.auto.tfvars`. Um valor, uma fonte: perguntá-los no bootstrap criaria a
segunda, e a cópia que ficasse para trás só apareceria como 401 no
`terraform plan`.

⚠️ **O `vault.yml.example` tem 45 chaves de topo e não é o mesmo conjunto.** Ele
inclui SSID, nome de usuário e outras chaves que o bootstrap não trata. Ou seja,
o exemplo não é um retrato fiel do que o `make bootstrap` produz — conferir um
contra o outro vai acusar diferença, e a diferença é conhecida.

- **Geradas sem pergunta** — senhas de banco, chaves de assinatura, JWT e as
  duas do NUT: quem as lê é o Ansible, e 32 bytes aleatórios bastam.
- **Perguntadas, com sugestão** — toda senha que uma PESSOA digita (Portainer,
  Grafana, as quatro do Wi-Fi, SMB do backup, 2º admin do NAS, admin do
  OPNsense) e os quatro nomes de Wi-Fi. Enter aceita a sugestão; a sugestão
  usa só letras e dígitos, porque a console do noVNC com teclado ABNT troca
  símbolos. Nome de Wi-Fi de exemplo do repositório é recusado.
  `make bootstrap ARGS=--senhas` pergunta todas de novo (Enter mantém a atual).
- **8 externas** — Cloudflare, GeoIP, ETPro, a chave do Tailscale e afins. Impossíveis de gerar. O
  script imprime a URL do console e o comando que as produz, e aceita vazio: o
  `validate_vault.yml` cobra depois.
- **6 do OPNsense**, que o `01-opnsense-setup.yml` exige. Admin com senha
  gerada (vai para o arquivo de credenciais) e hash bcrypt dela; root com a
  senha que você definiu na instalação do firewall (perguntada, com
  confirmação); chave do admin = a chave SSH deste bootstrap; certificado da GUI
  autoassinado (`openssl`); senha PPPoE perguntada (Enter deixa vazia). O bcrypt
  vem do módulo `bcrypt` do Python ou do `mkpasswd` (pacote `whois`) — o script
  confere o prefixo `$2b$`/`$2y$`, porque hash de outro algoritmo deixaria o
  firewall sem GUI.

**Segredo já existente é preservado.** O script lê o vault atual e reaproveita
o que estiver lá. Rotação é decisão, não efeito colateral de rodar um comando.

### O arquivo de credenciais

Nem todo segredo é só de máquina: você precisa saber a senha do Portainer, do
Grafana e do Wi-Fi para conseguir logar. Imprimir no terminal é ruim — vai para
o scrollback, para o log do tmux, para o buffer do emulador. Não te dar é pior.

As senhas de uso humano vão para `CREDENCIAIS.local.txt`, modo `0600` e
gitignorado. Importe o arquivo pelo gerenciador de senhas e confirme a guarda.
Se a nova exportação divergir da existente, o bootstrap pede que você guarde
e retire o arquivo anterior do caminho antes de tentar novamente.

## Garantias de segurança

- **Nenhuma saída é escrita sem `git check-ignore` passar.** O repositório já
  foi contaminado por arquivo gerado em caminho errado; a checagem é
  incondicional e aborta antes de escrever.
- **Modo restrito desde a criação** (`os.open` com `0600`), não `chmod` depois —
  criar `0644` e ajustar deixa uma janela em que o segredo é legível por
  qualquer usuário da máquina.
- **Nada é lido por argumento de comando.** Argumento aparece em `ps` para
  qualquer usuário; segredo entra por `getpass`, sem eco.
- **O vault nunca passa por arquivo em texto puro no disco.** Falha no meio da
  escrita remove o arquivo parcial em vez de deixar um vault pela metade.
- **Vault existente é completado, nunca sobrescrito.** Só entra chave ausente
  ou vazia nele; valor preenchido não é tocado. Recifra pelo stdin para um
  temporário ao lado e troca no fim.
- **Chave SSH pergunta sobre passphrase**, com o padrão sendo *com*. Chave sem
  passphrase dá acesso root à frota inteira num arquivo.

### Execução interrompida

A troca é atômica por arquivo. Se a execução parar entre duas trocas, algumas
saídas podem já estar atualizadas. Repita o pré-voo com as mesmas respostas. Se
havia rotação em curso, confira em quais ambientes a rotação chegou ao vault
e se o arquivo de credenciais foi gerado antes de iniciar outra rotação.

Se houver só metade do par SSH, o bootstrap para. Preserve o arquivo existente
e restaure a metade correspondente do backup. Quando só a chave pública faltar,
ela pode ser reconstruída a partir da privada. Se a privada foi perdida, a
substituição do par exige atualizar o acesso aos hosts.

## Ordem em relação às outras ferramentas

1. **`make bootstrap`** ← aqui
2. `IaC/terraform/proxmox/` — cria VMs e CTs (`terraform.tfvars` já preenchido)
3. `IaC/ansible/playbooks/00-*` a `05-*` — sistema, cluster e stacks

O passo 3 depende do inventário e do vault que este script gera. O passo 2
depende do `terraform.tfvars`. Rodar o Ansible antes do bootstrap falha com
variável indefinida, que é o desfecho desejado — ver a regra de não usar
`default()` em variável de segredo no [`CLAUDE.md`](../../CLAUDE.md).

## Testes

```bash
python3 IaC/bootstrap/test_render.py
```

Exercita os renderizadores contra os **consumidores reais**, não contra
aproximações: `ansible-inventory` para o `hosts.ini`, `yaml.safe_load` para o
vault, `terraform fmt` para o tfvars, e o próprio motor de regex do gate para os
padrões. Também verifica que prod e dev recebem senhas de banco distintas, e que
nenhum segredo de máquina vaza para o arquivo de credenciais.
