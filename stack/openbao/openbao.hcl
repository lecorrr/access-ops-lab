# The company's password store. After a restart it unseals itself with the key from .env, and
# on its very first start it sets itself up from the requests below: nobody ever holds a root
# token, because the one used here is revoked when the last request is done.

ui            = false
disable_mlock = true
api_addr      = "http://openbao:8200"
cluster_addr  = "http://openbao:8201"

storage "raft" {
  path    = "/openbao/file"
  node_id = "lab"
}

listener "tcp" {
  address     = "0.0.0.0:8200"
  tls_disable = true
}

seal "static" {
  current_key_id = "lab-1"
  current_key    = "env://OPENBAO_SEAL_KEY"
}

initialize "store" {
  request "mount-ops" {
    operation = "update"
    path      = "sys/mounts/ops"
    data = {
      type        = "kv"
      description = "Credentials of the services"
      options     = { version = "2" }
    }
  }
  request "mount-envelopes" {
    operation = "update"
    path      = "sys/mounts/envelopes"
    data = {
      type        = "kv"
      description = "First passwords, each read once by its owner"
      options     = { version = "2" }
    }
  }
}

initialize "desk" {
  request "policy" {
    operation = "update"
    path      = "sys/policies/acl/desk"
    data = {
      policy = <<-RULES
        path "ops/data/*"           { capabilities = ["create", "read", "update"] }
        path "ops/metadata/*"       { capabilities = ["read", "list"] }
        path "ops/destroy/*"        { capabilities = ["update"] }
        path "envelopes/data/*"     { capabilities = ["create", "read", "update"] }
        path "envelopes/metadata/*" { capabilities = ["create", "update", "delete", "read"] }
      RULES
    }
  }
  request "approle" {
    operation = "update"
    path      = "sys/auth/approle"
    data      = { type = "approle" }
  }
  request "role" {
    operation = "update"
    path      = "auth/approle/role/desk"
    data = {
      token_policies = ["desk"]
      token_ttl      = "20m"
      token_max_ttl  = "1h"
    }
  }
  request "role-id" {
    operation = "update"
    path      = "auth/approle/role/desk/role-id"
    data = {
      role_id = { eval_type = "string", eval_source = "env", env_var = "OPENBAO_ROLE_ID" }
    }
  }
  request "secret-id" {
    operation = "update"
    path      = "auth/approle/role/desk/custom-secret-id"
    data = {
      secret_id = { eval_type = "string", eval_source = "env", env_var = "OPENBAO_SECRET_ID" }
    }
  }
}
