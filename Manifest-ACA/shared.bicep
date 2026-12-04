// What the platform's identities need in the shared resource group (helix-agentcore): read the shared Key Vault, and
// sign in to the shared Azure Managed Redis with Entra (an access-policy assignment, as the laptop's own login has).
targetScope = 'resourceGroup'

param principalIds array
param vaultName string
param redisName string

var keyVaultSecretsUser = '4633458b-17de-408a-b874-0445c86b69e6'

resource vault 'Microsoft.KeyVault/vaults@2023-07-01' existing = {
  name: vaultName
}

resource readSecrets 'Microsoft.Authorization/roleAssignments@2022-04-01' = [for p in principalIds: {
  name: guid(vault.id, p, keyVaultSecretsUser)
  scope: vault
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', keyVaultSecretsUser)
    principalId: p
    principalType: 'ServicePrincipal'
  }
}]

resource redis 'Microsoft.Cache/redisEnterprise@2025-07-01' existing = {
  name: redisName
}

resource redisDb 'Microsoft.Cache/redisEnterprise/databases@2025-07-01' existing = {
  parent: redis
  name: 'default'
}

// Redis takes one access-policy change at a time.
@batchSize(1)
resource redisAccess 'Microsoft.Cache/redisEnterprise/databases/accessPolicyAssignments@2025-07-01' = [for p in principalIds: {
  parent: redisDb
  name: p
  properties: {
    accessPolicyName: 'default'
    user: {
      objectId: p
    }
  }
}]
