# ==============================================================================
# VARIÁVEIS DE ENTRADA
# ------------------------------------------------------------------------------
# Nenhuma variável abaixo que carregue um IP/gateway/URL real de infraestrutura
# tem `default`. Ausência de valor deve ABORTAR o plano (erro de variável
# obrigatória), nunca cair silenciosamente num IP público de exemplo. O valor
# real só existe no terraform.tfvars local (git-ignorado) - é o equivalente,
# no mundo Terraform, do Ansible Vault usado no restante do repositório.
# Use terraform.tfvars.example como modelo (valores nele são fictícios,
# faixas RFC 5737 reservadas para documentação, nunca IPs reais do homelab).
# ==============================================================================

# ------------------------------------------------------------------------------
# Autenticação / Endpoint da API do Proxmox VE
# ------------------------------------------------------------------------------

# ------------------------------------------------------------------------------
# Credenciais de API - UM CONJUNTO POR NÓ
# ------------------------------------------------------------------------------
# Os dois hipervisores são independentes (não há cluster - ver providers.tf), e
# a consequência é direta: cada um tem a própria API e o próprio token. Um
# `terraform@pve` criado no nó primário simplesmente não existe no secundário,
# porque não há banco de usuários compartilhado entre eles. São dois
# `pveum user token add`, um em cada shell.
variable "proxmox_api_url_primary" {
  type        = string
  description = "URL da API do nó PRIMÁRIO (endpoint HTTPS, porta 8006). Sem default: preencha em terraform.tfvars."
}

variable "proxmox_api_url_secondary" {
  type        = string
  description = "URL da API do nó SECUNDÁRIO. É outro endpoint, não o mesmo com outro nome: sem cluster, cada nó só responde por si."
}

variable "proxmox_api_token_id_primary" {
  type        = string
  description = <<-EOT
    Token ID da API do nó PRIMÁRIO, no formato usuario@realm!nome-do-token.
    Deve apontar para um usuário DEDICADO com role customizada de menor
    privilégio (ver README) - NUNCA use root@pam!... aqui: root@pam ignora
    toda e qualquer ACL/role no Proxmox, então "role customizada" seria só
    decoração, o token continuaria com acesso total ao nó.
  EOT
}

variable "proxmox_api_token_secret_primary" {
  type        = string
  description = "Secret do Token de API do nó PRIMÁRIO."
  sensitive   = true
}

variable "proxmox_api_token_id_secondary" {
  type        = string
  description = "Token ID da API do nó SECUNDÁRIO. Criado separadamente, no shell daquele nó - ver README."
}

variable "proxmox_api_token_secret_secondary" {
  type        = string
  description = "Secret do Token de API do nó SECUNDÁRIO."
  sensitive   = true
}

variable "proxmox_ssh_username" {
  type        = string
  description = "Usuário de SO usado via SSH pelo provider bpg/proxmox para operações de arquivo no host (upload de ISO, import de disco). Independente do usuário/token da API."
  default     = "root"
}

# ------------------------------------------------------------------------------
# Nós do cluster Proxmox VE
# ------------------------------------------------------------------------------

variable "proxmox_node_primary" {
  type        = string
  description = "Nome do Nó 1 Proxmox Principal (Gateway/Core)."
}

variable "proxmox_node_secondary" {
  type        = string
  description = "Nome do Nó 2 Proxmox Secundário (Storage NAS & Swarm Worker)."
}

# ------------------------------------------------------------------------------
# Acesso SSH inicial (cloud-init / LXC user_account)
# ------------------------------------------------------------------------------

variable "ssh_public_key" {
  type        = string
  description = "Chave SSH pública injetada via cloud-init (VMs) ou user_account (LXC) nas VMs/CTs. Sem default proposital: uma chave pública ausente deve falhar o plano, não silenciosamente deixar a máquina sem acesso."

  validation {
    condition     = can(regex("^ssh-(ed25519|rsa|ecdsa)[a-zA-Z0-9-]* ", var.ssh_public_key))
    error_message = "ssh_public_key precisa começar com \"ssh-ed25519 \", \"ssh-rsa \" ou \"ssh-ecdsa...\" (chave pública OpenSSH válida, não um caminho de arquivo nem a chave privada)."
  }
}

# ------------------------------------------------------------------------------
# Infraestrutura Proxmox comum (bridge, storage) - não sensível, mas
# centralizado aqui para eliminar os hardcodes repetidos em main.tf.
# ------------------------------------------------------------------------------

variable "network_bridge" {
  type        = string
  description = "Nome da bridge Proxmox (vSwitch) VLAN-aware usada por todas as VMs/CTs. Ver ansible/templates/proxmox/proxmox_interfaces.j2 para a config de trunk correspondente no host."
  default     = "vmbr0"
}

variable "vm_datastore_id" {
  type        = string
  description = "Datastore (storage Proxmox) usado para os discos de VMs/CTs (ex.: LVM-Thin local)."
  default     = "local-lvm"
}

variable "file_datastore_id" {
  type        = string
  description = "Datastore de conteúdo 'iso'/arquivo usado para ISOs e imagens cloud baixadas (storage tipo diretório, ex. 'local'). Precisa ser DIFERENTE de vm_datastore_id quando este for um storage de blocos (LVM-Thin não guarda arquivo solto)."
  default     = "local"
}

# O template LXC não é mais um arquivo que alguém baixa à mão com `pveam
# download` antes do primeiro apply: o Terraform o baixa, valida o sha512 e o
# deixa no storage de cada nó (ver proxmox_download_file.lxc_template em
# main.tf). Um passo manual a menos, e a integridade passa a ser verificada.
variable "container_template_url" {
  type        = string
  description = "URL do template LXC usado pelos CTs Docker Swarm (produção e dev) - mesma imagem para garantir paridade de guest entre prod e dev."
  default     = "http://download.proxmox.com/images/system/debian-13-standard_13.6-1_amd64.tar.zst"
}

variable "container_template_checksum" {
  type        = string
  description = "Checksum (SHA512) do template em container_template_url, publicado pelo Proxmox em download.proxmox.com/images/aplinfo-pve-9.dat. Atualize junto com a URL."
  default     = "4c0c27ca6ceab5ef0b84db57825a00f26157ef1854bafe97297813e1cbe8ecb8cc9c453cab6b3b0efe1ba193a50c47ece1e41d950e411b8730b835b71e9e754b"
}

variable "vlan_homelab" {
  type        = number
  description = "VLAN ID da rede HOMELAB onde vivem os CTs do Swarm e a VM do OMV."
  default     = 20
}

# ------------------------------------------------------------------------------
# VM 100 - OPNsense (WAN via PCI passthrough + ISO de instalação)
# ------------------------------------------------------------------------------

# Mesma troca do template LXC: o Terraform baixa a ISO, confere o sha256 e a
# descomprime (o projeto publica .iso.bz2). Continua indo para um storage
# LOCAL, nunca para o do NAS - a VM que serviria esse storage é justamente uma
# das que ainda não bootaram nesta altura.
variable "opnsense_agent_enabled" {
  type        = bool
  description = "Liga o QEMU Guest Agent na VM do firewall. Só a CRIAÇÃO (fase 1, ISO ainda não instalada, sem os-qemu-guest-agent no guest) passa `-var opnsense_agent_enabled=false`; daí em diante vale o default, depois que playbooks/network/01-opnsense-setup.yml instalou o pacote."
  default     = true
}

variable "opnsense_iso_url" {
  type        = string
  description = "URL da imagem de instalação do OPNsense (.iso.bz2 publicado pelo projeto)."
  default     = "https://mirrors.dotsrc.org/opnsense/releases/26.7/OPNsense-26.7-dvd-amd64.iso.bz2"
}

variable "opnsense_iso_checksum" {
  type        = string
  description = "Checksum (SHA256) do ARQUIVO COMPRIMIDO em opnsense_iso_url, conforme OPNsense-<versão>-checksums-amd64.sha256. É o .bz2 que é verificado, não a ISO já descomprimida."
  default     = "95cafedda6d5b22ce832e249dc2309110fbee19f813ad78cf28bb3d387186bfb"
}

variable "opnsense_iso_file_name" {
  type        = string
  description = "Nome do arquivo já descomprimido no datastore - é o que forma o file_id usado no boot da VM 100."
  default     = "OPNsense-26.7-dvd-amd64.iso"
}

# ------------------------------------------------------------------------------
# CT 200 / CT 201 - Docker Swarm (produção)
# ------------------------------------------------------------------------------

variable "docker_swarm_node01_ip" {
  type        = string
  description = "IP estático (CIDR, ex.: 192.168.x.x/24) do CT 200 (docker-swarm-node01) na VLAN homelab."
}

variable "docker_swarm_node02_ip" {
  type        = string
  description = "IP estático (CIDR) do CT 201 (docker-swarm-node02) na VLAN homelab."
}

variable "swarm_gateway" {
  type        = string
  description = "Gateway IPv4 (sem CIDR) da VLAN homelab, usado pelos CTs de produção e dev e pela VM do OMV."
}

variable "guest_search_domain" {
  type        = string
  default     = "home.arpa"
  description = <<-EOT
    Domínio de busca escrito no cloud-init de todo convidado, e daí no
    `search` do resolvedor do sistema. Declarado aqui de propósito: sem este
    bloco o provider não gerencia o campo, o convidado herda o que estiver no
    Proxmox e o valor deixa de ter dono.

    O default é `home.arpa` para casar com o domínio de sistema do firewall.
    NÃO aponte para o domínio que carrega o override curinga do proxy reverso:
    um cliente que sufixe um nome externo já resolvido - `stun.exemplo.net`
    virando `stun.exemplo.net.<curinga>` - recebe o IP do proxy em vez de
    NXDOMAIN, e passa a conversar com o equipamento errado sem erro nenhum.
    Medido em 09/09/2026: 1.292 consultas por dia nesse formato, vindas de
    três hosts.
  EOT
}

# ------------------------------------------------------------------------------
# VM 300 - OpenMediaVault (imagem cloud-init Debian 12 genericcloud)
# ------------------------------------------------------------------------------

variable "omv_nas_ip" {
  type        = string
  description = "IP estático (CIDR) da VM 300 (OpenMediaVault) na VLAN homelab. É a única rota pela qual ansible/playbooks/00-omv-setup.yml alcança a máquina - sem IP determinístico via cloud-init, o playbook não tem para onde conectar."
}

variable "omv_cloud_image_url" {
  type        = string
  description = "URL da imagem cloud (qcow2) do Debian 13 'genericcloud' usada para provisionar a VM do OMV via disk.file_id + cloud-init. Build datada de propósito: 'latest' muda sozinha e invalidaria o checksum abaixo sem nenhuma alteração no repositório."
  default     = "https://cloud.debian.org/images/cloud/trixie/20260819-2575/debian-13-genericcloud-amd64-20260819-2575.qcow2"
}

variable "omv_cloud_image_checksum" {
  type        = string
  description = "Checksum (SHA512) da imagem em omv_cloud_image_url, validado pelo proxmox_virtual_environment_download_file no momento do download. Atualize junto com a URL a cada bump de versão da imagem (SHA512SUMS publicado pelo projeto Debian)."
  default     = "77429b411b39b43f914dc9d14bf34aa315489a1a12b5429f72e5b483bdda23c65698d33443c85d3f3ad7c3a0828ae60845406d6b99646342554d17abae29c2a3"
}

variable "omv_cloud_image_checksum_algorithm" {
  type        = string
  description = "Algoritmo do checksum em omv_cloud_image_checksum."
  default     = "sha512"
}

variable "omv_disk_size" {
  type        = number
  description = "Tamanho (GB) do disco principal da VM do OMV (a imagem cloud é importada e depois redimensionada para este valor). Só sistema: os dados ficam nos HDDs da controladora. 16 e não 64 para caber no thin pool de ~54 GB do nó secundário."
  default     = 16
}

# ------------------------------------------------------------------------------
# CT 210 - Nó de desenvolvimento (dev), paridade de guest com prod (200/201)
# ------------------------------------------------------------------------------

variable "dev_node_ip" {
  type        = string
  description = "IP estático (CIDR) do CT 210 (dev) na VLAN homelab. Convenção deste homelab: .10-.19 reservados para infra de produção, .20 em diante para dev/testes."
}

variable "dev_node_cores" {
  type        = number
  description = "CPU cores do CT 210 (dev) - deliberadamente menor que produção (200/201) para não competir por recursos com o Swarm real."
  default     = 2
}

variable "dev_node_memory" {
  type        = number
  description = "RAM dedicada (MB) do CT 210 (dev)."
  default     = 2048
}

variable "dev_node_swap" {
  type        = number
  description = "Swap (MB) do CT 210 (dev)."
  default     = 512
}

variable "dev_node_disk_size" {
  type        = number
  description = "Disco (GB) do CT 210 (dev) - deliberadamente menor que produção (200/201), e pequeno porque divide o thin pool de ~54 GB do nó secundário."
  default     = 16
}

# ------------------------------------------------------------------------------
# CT do Orca (servidor headless do Orca)
# ------------------------------------------------------------------------------

# Repo público: sem default, o valor real vive só no terraform.tfvars.
variable "orca_vm_id" {
  type        = number
  description = "VMID do CT do Orca. Sem default: obrigatório no terraform.tfvars (igual a orca_vmid do group_vars/orca/99-local.yml)."

  validation {
    condition     = var.orca_vm_id >= 100 && floor(var.orca_vm_id) == var.orca_vm_id
    error_message = "orca_vm_id tem de ser o VMID inteiro (>= 100) do CT do Orca, no terraform.tfvars."
  }
}

variable "orca_hostname" {
  type        = string
  description = "Hostname do CT do Orca. Sem default: obrigatório no terraform.tfvars (igual a orca_hostname do group_vars/orca/99-local.yml)."

  validation {
    condition     = can(regex("^[a-z0-9][a-z0-9-]*$", var.orca_hostname))
    error_message = "orca_hostname tem de ser um hostname (minúsculas, dígitos e hífen), no terraform.tfvars."
  }
}

variable "orca_node_ip" {
  type        = string
  description = "IP estático (CIDR) do CT do Orca na VLAN homelab."

  validation {
    condition     = can(cidrhost(var.orca_node_ip, 0))
    error_message = "orca_node_ip tem de ser IPv4 em notação CIDR (ex.: 192.0.2.10/24)."
  }
}

variable "orca_node_cores" {
  type        = number
  description = "CPU cores do CT do Orca."
  default     = 2
}

variable "orca_node_memory" {
  type        = number
  description = "RAM dedicada (MB) do CT do Orca."
  default     = 4096
}

variable "orca_node_swap" {
  type        = number
  description = "Swap (MB) do CT do Orca."
  default     = 1024
}

variable "orca_node_disk_size" {
  type        = number
  description = "Disco (GB) do CT do Orca. Divide o thin pool de ~54 GB do nó secundário."
  default     = 24
}

# ------------------------------------------------------------------------------
# CT da mídia (stacks de mídia em Docker comum)
# ------------------------------------------------------------------------------

# Repo público: sem default, o valor real vive só no terraform.tfvars.
variable "midia_vm_id" {
  type        = number
  description = "VMID do CT da mídia. Sem default: obrigatório no terraform.tfvars (igual a midia_vmid do group_vars/midia/99-local.yml)."

  validation {
    condition     = var.midia_vm_id >= 100 && floor(var.midia_vm_id) == var.midia_vm_id
    error_message = "midia_vm_id tem de ser o VMID inteiro (>= 100) do CT da mídia, no terraform.tfvars."
  }
}

variable "midia_hostname" {
  type        = string
  description = "Hostname do CT da mídia. Sem default: obrigatório no terraform.tfvars (igual a midia_hostname do group_vars/midia/99-local.yml)."

  validation {
    condition     = can(regex("^[a-z0-9][a-z0-9-]*$", var.midia_hostname))
    error_message = "midia_hostname tem de ser um hostname (minúsculas, dígitos e hífen), no terraform.tfvars."
  }
}

variable "midia_node_ip" {
  type        = string
  description = "IP estático (CIDR) do CT da mídia na VLAN homelab."

  validation {
    condition     = can(cidrhost(var.midia_node_ip, 0))
    error_message = "midia_node_ip tem de ser IPv4 em notação CIDR (ex.: 192.0.2.10/24)."
  }
}

variable "midia_node_cores" {
  type        = number
  description = "CPU cores do CT da mídia."
  default     = 4
}

# D1 do plano da stack de mídia: teto de 6 GB, com o node local do Tdarr em 1 worker.
variable "midia_node_memory" {
  type        = number
  description = "RAM dedicada (MB) do CT da mídia."
  default     = 6144
}

variable "midia_node_swap" {
  type        = number
  description = "Swap (MB) do CT da mídia."
  default     = 1024
}

variable "midia_node_disk_size" {
  type        = number
  description = "Disco (GB) do CT da mídia: SO, Docker e /srv/containers. Divide o thin pool do nó secundário."
  default     = 16
}

# ------------------------------------------------------------------------------
# CT do Hermes (Hermes Agent)
# ------------------------------------------------------------------------------

# Repo público: sem default, o valor real vive só no terraform.tfvars.
variable "hermes_vm_id" {
  type        = number
  description = "VMID do CT do Hermes. Sem default: obrigatório no terraform.tfvars."

  validation {
    condition     = var.hermes_vm_id >= 100 && floor(var.hermes_vm_id) == var.hermes_vm_id
    error_message = "hermes_vm_id tem de ser o VMID inteiro (>= 100) do CT do Hermes, no terraform.tfvars."
  }
}

variable "hermes_hostname" {
  type        = string
  description = "Hostname do CT do Hermes. Sem default: obrigatório no terraform.tfvars."

  validation {
    condition     = can(regex("^[a-z0-9][a-z0-9-]*$", var.hermes_hostname))
    error_message = "hermes_hostname tem de ser um hostname (minúsculas, dígitos e hífen), no terraform.tfvars."
  }
}

variable "hermes_node_ip" {
  type        = string
  description = "IP estático (CIDR) do CT do Hermes na VLAN homelab."

  validation {
    condition     = can(cidrhost(var.hermes_node_ip, 0))
    error_message = "hermes_node_ip tem de ser IPv4 em notação CIDR (ex.: 192.0.2.10/24)."
  }
}

variable "hermes_node_cores" {
  type        = number
  description = "CPU cores do CT do Hermes."
  default     = 2
}

variable "hermes_node_memory" {
  type        = number
  description = "RAM dedicada (MB) do CT do Hermes."
  default     = 4096
}

variable "hermes_node_swap" {
  type        = number
  description = "Swap (MB) do CT do Hermes."
  default     = 1024
}

variable "hermes_node_disk_size" {
  type        = number
  description = "Disco (GB) do CT do Hermes. Divide o thin pool de ~54 GB do nó secundário."
  default     = 20
}

# ------------------------------------------------------------------------------
# CT da agenda do segundo-cerebro-feeder (scf-agenda)
# ------------------------------------------------------------------------------

# Repo público: sem default, o valor real vive só no terraform.tfvars.
variable "scf_agenda_vm_id" {
  type        = number
  description = "VMID do CT da agenda. Sem default: obrigatório no terraform.tfvars."

  validation {
    condition     = var.scf_agenda_vm_id >= 100 && floor(var.scf_agenda_vm_id) == var.scf_agenda_vm_id
    error_message = "scf_agenda_vm_id tem de ser o VMID inteiro (>= 100) do CT da agenda, no terraform.tfvars."
  }
}

variable "scf_agenda_hostname" {
  type        = string
  description = "Hostname do CT da agenda. Sem default: obrigatório no terraform.tfvars."

  validation {
    condition     = can(regex("^[a-z0-9][a-z0-9-]*$", var.scf_agenda_hostname))
    error_message = "scf_agenda_hostname tem de ser um hostname (minúsculas, dígitos e hífen), no terraform.tfvars."
  }
}

variable "scf_agenda_node_ip" {
  type        = string
  description = "IP estático (CIDR) do CT da agenda na VLAN homelab."

  validation {
    condition     = can(cidrhost(var.scf_agenda_node_ip, 0))
    error_message = "scf_agenda_node_ip tem de ser IPv4 em notação CIDR (ex.: 192.0.2.10/24)."
  }
}

# Tag e digest: o digest é o que o PVE baixa; a tag é só legenda. Trocar o
# digest recria o CT.
variable "scf_agenda_imagem" {
  type        = string
  description = "Imagem OCI da fábrica do CT da agenda (ghcr.io/gleitoncampos/scf-agenda:<tag>@sha256:<64>)."

  validation {
    condition     = can(regex("^ghcr\\.io/gleitoncampos/scf-agenda:[0-9A-Za-z._-]+@sha256:[0-9a-f]{64}$", var.scf_agenda_imagem))
    error_message = "scf_agenda_imagem tem de ser ghcr.io/gleitoncampos/scf-agenda:<tag>@sha256:<64 hex>, no terraform.tfvars."
  }
}

variable "scf_agenda_cores" {
  type        = number
  description = "CPU cores do CT da agenda."
  default     = 2
}

variable "scf_agenda_memory" {
  type        = number
  description = "RAM dedicada (MB) do CT da agenda. O nó secundário já está sobrecomprometido; a agenda roda de madrugada."
  default     = 3072
}

variable "scf_agenda_swap" {
  type        = number
  description = "Swap (MB) do CT da agenda."
  default     = 2048
}

variable "scf_agenda_disk_size" {
  type        = number
  description = "Disco (GB) do CT da agenda: imagem, imagens scf-* do feeder e estado. Cresce depois com pct resize."
  default     = 16
}
