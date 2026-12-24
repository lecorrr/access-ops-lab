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

# Who read which password, and when. The values themselves are hashed.
audit "file" "log" {
  options = { file_path = "stdout" }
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

# The way in for people. A keeper reads the passwords of the services when the desk cannot. The
# emergency account from .env lets keepers in and shows them out, and reads no password itself.
initialize "keepers" {
  request "keeper-policy" {
    operation = "update"
    path      = "sys/policies/acl/keeper"
    data = {
      policy = <<-RULES
        path "ops/data/*"     { capabilities = ["read"] }
        path "ops/metadata/*" { capabilities = ["read", "list"] }
      RULES
    }
  }
  request "doorkeeper-policy" {
    operation = "update"
    path      = "sys/policies/acl/doorkeeper"
    data = {
      policy = <<-RULES
        path "auth/userpass/users" { capabilities = ["list"] }
        path "auth/userpass/users/*" {
          capabilities       = ["create", "read", "update", "delete"]
          allowed_parameters = { "password" = [], "token_policies" = [["keeper"]] }
        }
        path "auth/userpass/users/root-admin"          { capabilities = ["deny"] }
        path "auth/userpass/users/root-admin/password" { capabilities = ["update"] }
        path "sys/leases/revoke-prefix/auth/userpass/login/*" { capabilities = ["update", "sudo"] }
      RULES
    }
  }
  request "userpass" {
    operation = "update"
    path      = "sys/auth/userpass"
    data = {
      type   = "userpass"
      config = { default_lease_ttl = "15m", max_lease_ttl = "1h" }
    }
  }
  request "doorkeeper" {
    operation = "update"
    path      = "auth/userpass/users/root-admin"
    data = {
      password       = { eval_type = "string", eval_source = "env", env_var = "OPENBAO_ADMIN_PASSWORD" }
      token_policies = ["doorkeeper"]
    }
  }
}

# Two ways in, for two processes. The runner replaces the passwords of the services and seals
# first passwords, which it cannot read back. The pages open those and can do nothing else.
initialize "desk" {
  request "runner-policy" {
    operation = "update"
    path      = "sys/policies/acl/desk-runner"
    data = {
      policy = <<-RULES
        path "ops/data/*"           { capabilities = ["create", "read", "update"] }
        path "ops/metadata/*"       { capabilities = ["read", "list"] }
        path "ops/destroy/*"        { capabilities = ["update"] }
        path "envelopes/data/*"     { capabilities = ["create", "update"] }
        path "envelopes/metadata/*" { capabilities = ["create", "update", "delete"] }
      RULES
    }
  }
  request "web-policy" {
    operation = "update"
    path      = "sys/policies/acl/desk-web"
    data = {
      policy = <<-RULES
        path "envelopes/data/*"     { capabilities = ["read"] }
        path "envelopes/metadata/*" { capabilities = ["delete"] }
      RULES
    }
  }
  request "approle" {
    operation = "update"
    path      = "sys/auth/approle"
    data      = { type = "approle" }
  }
  request "runner" {
    operation = "update"
    path      = "auth/approle/role/desk-runner"
    data = {
      token_policies = ["desk-runner"]
      token_ttl      = "20m"
      token_max_ttl  = "1h"
    }
  }
  request "runner-role-id" {
    operation = "update"
    path      = "auth/approle/role/desk-runner/role-id"
    data = {
      role_id = { eval_type = "string", eval_source = "env", env_var = "OPENBAO_ROLE_ID" }
    }
  }
  request "runner-secret-id" {
    operation = "update"
    path      = "auth/approle/role/desk-runner/custom-secret-id"
    data = {
      secret_id = { eval_type = "string", eval_source = "env", env_var = "OPENBAO_SECRET_ID" }
    }
  }
  request "web" {
    operation = "update"
    path      = "auth/approle/role/desk-web"
    data = {
      token_policies = ["desk-web"]
      token_ttl      = "20m"
      token_max_ttl  = "1h"
    }
  }
  request "web-role-id" {
    operation = "update"
    path      = "auth/approle/role/desk-web/role-id"
    data = {
      role_id = { eval_type = "string", eval_source = "env", env_var = "OPENBAO_WEB_ROLE_ID" }
    }
  }
  request "web-secret-id" {
    operation = "update"
    path      = "auth/approle/role/desk-web/custom-secret-id"
    data = {
      secret_id = { eval_type = "string", eval_source = "env", env_var = "OPENBAO_WEB_SECRET_ID" }
    }
  }
}
