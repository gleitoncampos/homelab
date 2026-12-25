# Regras do tflint para IaC/terraform. O plugin `terraform` vem embutido na
# imagem: nada a baixar, e o tflint roda sem rede (.githooks/tf-check.sh).
plugin "terraform" {
  enabled = true
  preset  = "recommended"
}
