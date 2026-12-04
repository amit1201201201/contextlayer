// The whole Agent Helix product on Azure Container Apps, in the coded-apps environment (cae-helixapps) so coded apps
// reach the Capability Gateway internally (decision 1 of the SDK plan).
//
// Two phases, both driven by deploy.py:
//   infra  (deployApps=false): identities and their roles, the Helix file share, Postgres.
//   apps   (deployApps=true):  every container app and the Helix migrate job, from the `apps` list deploy.py renders.
//
// Portable to AKS: images, settings (env + Key Vault through DefaultAzureCredential / AZURE_CLIENT_ID), the migrate
// job and the shared file volume all map one-to-one onto Deployments, a Job, a PVC and workload identity.
targetScope = 'resourceGroup'

param location string = resourceGroup().location
param deployApps bool = false
param deployDb bool = true

param envName string = 'cae-helixapps'
param acrName string = 'acrhelixappsb676tp'
param blobAccountName string = 'sthelixappsb676tp'
param appsVaultName string = 'kv-helixapps-b676tp'
param sharedRg string = 'helix-agentcore'
param sharedVaultName string = 'helix-agentcore-kv2'
param redisName string = 'helix-agentcore'

// Where Postgres runs. This subscription cannot create Burstable servers in Central India (SkuNotAvailable), so it is
// South India, like the DataBot server: each query adds ~20-30 ms against the Central India apps.
param pgLocation string = location
param pgServerName string = 'pg-agenthelix-${pgLocation}-${uniqueString(resourceGroup().id)}'
param pgAdminUser string = 'helixadmin'
@secure()
param pgAdminPassword string = ''
@description('The deploying machine, allowed through the Postgres firewall for the one-time data copy. Empty: none.')
param clientIp string = ''

@description('Rendered by deploy.py: one entry per container app or job.')
param apps array = []
@description('Blob containers Agent Fabric writes to (its AZURE_STORAGE_CONTAINER_NAME and release-documents container).')
param afBlobContainers array = []

var sharedVaultUri = 'https://${sharedVaultName}${environment().suffixes.keyvaultDns}/'
var role = {
  acrPull: '7f951dda-4ed3-4680-a7ca-43fe172d538d'
  acrPush: '8311e382-0749-4cb8-b61a-304f252e45ec'
  acrDelete: 'c2f4ef07-c644-48eb-af81-4b1b4947fb11'
  contributor: 'b24988ac-6180-42a0-ab88-20f7382dd24c'
  blobContributor: 'ba92f5b4-2d11-453d-a403-e96b0029c9fe'
  kvSecretsOfficer: 'b86a8fe4-44ce-4948-aee5-eccb2c155cd7'
  rbacAdmin: 'f58310d9-a9f6-439a-9e8d-f62e7b41a168'
}

resource env 'Microsoft.App/managedEnvironments@2025-07-01' existing = {
  name: envName
}
resource acr 'Microsoft.ContainerRegistry/registries@2023-07-01' existing = {
  name: acrName
}
resource blob 'Microsoft.Storage/storageAccounts@2023-05-01' existing = {
  name: blobAccountName
}
resource appsVault 'Microsoft.KeyVault/vaults@2023-07-01' existing = {
  name: appsVaultName
}
resource blobService 'Microsoft.Storage/storageAccounts/blobServices@2023-05-01' existing = {
  parent: blob
  name: 'default'
}
resource afContainers 'Microsoft.Storage/storageAccounts/blobServices/containers@2023-05-01' = [for c in afBlobContainers: {
  parent: blobService
  name: c
  properties: {
    publicAccess: 'None'
  }
}]

// ----------------------------------------------------------------------------- identities
// Two, so only Agent Fabric holds the coded-app deployer's rights; every other service just reads its secrets.
resource platformId 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' = {
  name: 'id-agenthelix-platform'
  location: location
}
resource afId 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' = {
  name: 'id-agenthelix-agentfabric'
  location: location
}

// Who gets what, by identity NAME: role-assignment loops must be known before deployment starts, and the
// principal ids only exist once the identities do.
var identityOf = {
  platform: platformId.id
  agentfabric: afId.id
}
var grants = [
  { who: 'platform', role: role.acrPull, scope: 'acr' }
  { who: 'agentfabric', role: role.acrPull, scope: 'acr' }
  // Agent Fabric deploys coded apps: the same rights as id-helixapps-deployer.
  { who: 'agentfabric', role: role.acrPush, scope: 'acr' }
  { who: 'agentfabric', role: role.acrDelete, scope: 'acr' }
  { who: 'agentfabric', role: role.contributor, scope: 'rg' }
  { who: 'agentfabric', role: role.blobContributor, scope: 'blob' }
  { who: 'agentfabric', role: role.kvSecretsOfficer, scope: 'appsVault' }
  { who: 'agentfabric', role: role.rbacAdmin, scope: 'appsVault' }
]

resource acrGrants 'Microsoft.Authorization/roleAssignments@2022-04-01' = [for g in filter(grants, g => g.scope == 'acr'): {
  name: guid(acr.id, identityOf[g.who], g.role)
  scope: acr
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', g.role)
    principalId: g.who == 'platform' ? platformId.properties.principalId : afId.properties.principalId
    principalType: 'ServicePrincipal'
  }
}]
resource rgGrants 'Microsoft.Authorization/roleAssignments@2022-04-01' = [for g in filter(grants, g => g.scope == 'rg'): {
  name: guid(resourceGroup().id, identityOf[g.who], g.role)
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', g.role)
    principalId: g.who == 'platform' ? platformId.properties.principalId : afId.properties.principalId
    principalType: 'ServicePrincipal'
  }
}]
resource blobGrants 'Microsoft.Authorization/roleAssignments@2022-04-01' = [for g in filter(grants, g => g.scope == 'blob'): {
  name: guid(blob.id, identityOf[g.who], g.role)
  scope: blob
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', g.role)
    principalId: g.who == 'platform' ? platformId.properties.principalId : afId.properties.principalId
    principalType: 'ServicePrincipal'
  }
}]
resource vaultGrants 'Microsoft.Authorization/roleAssignments@2022-04-01' = [for g in filter(grants, g => g.scope == 'appsVault'): {
  name: guid(appsVault.id, identityOf[g.who], g.role)
  scope: appsVault
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', g.role)
    principalId: g.who == 'platform' ? platformId.properties.principalId : afId.properties.principalId
    principalType: 'ServicePrincipal'
  }
}]

module shared 'shared.bicep' = {
  name: 'agenthelix-shared-access'
  scope: resourceGroup(sharedRg)
  params: {
    principalIds: [platformId.properties.principalId, afId.properties.principalId]
    vaultName: sharedVaultName
    redisName: redisName
  }
}

// ----------------------------------------------------------------------------- Helix's shared files
// The Helix API and its worker are separate containers that both read and write release objects and approval
// evidence, so they share one Azure Files share (on AKS: a ReadWriteMany PVC). Its own small account: the
// coded-apps account has key access turned off, and Container Apps mounts Azure Files with the account key.
resource helixFiles 'Microsoft.Storage/storageAccounts@2023-05-01' = {
  name: 'stahvar${uniqueString(resourceGroup().id)}'
  location: location
  sku: {
    name: 'Standard_LRS'
  }
  kind: 'StorageV2'
  properties: {
    minimumTlsVersion: 'TLS1_2'
    allowBlobPublicAccess: false
    allowSharedKeyAccess: true
    supportsHttpsTrafficOnly: true
  }
}
resource helixFileService 'Microsoft.Storage/storageAccounts/fileServices@2023-05-01' = {
  parent: helixFiles
  name: 'default'
}
resource helixShare 'Microsoft.Storage/storageAccounts/fileServices/shares@2023-05-01' = {
  parent: helixFileService
  name: 'helix-var'
  properties: {
    shareQuota: 5
  }
}
resource envStorage 'Microsoft.App/managedEnvironments/storages@2025-07-01' = {
  parent: env
  name: 'helix-var'
  properties: {
    azureFile: {
      accountName: helixFiles.name
      accountKey: helixFiles.listKeys().keys[0].value
      shareName: helixShare.name
      accessMode: 'ReadWrite'
    }
  }
}

// ----------------------------------------------------------------------------- Postgres
// One database for every service, as on the laptop. Burstable B2s: 429 connections for nine services' pools.
resource pg 'Microsoft.DBforPostgreSQL/flexibleServers@2025-08-01' = if (deployDb) {
  name: pgServerName
  location: pgLocation
  sku: {
    name: 'Standard_B2s'
    tier: 'Burstable'
  }
  properties: {
    version: '18'
    administratorLogin: pgAdminUser
    administratorLoginPassword: pgAdminPassword
    storage: {
      storageSizeGB: 32
      autoGrow: 'Disabled'
    }
    backup: {
      backupRetentionDays: 7
      geoRedundantBackup: 'Disabled'
    }
    highAvailability: {
      mode: 'Disabled'
    }
    network: {
      publicNetworkAccess: 'Enabled'
    }
    authConfig: {
      activeDirectoryAuth: 'Disabled'
      passwordAuth: 'Enabled'
    }
  }
}
// Postgres takes one change at a time on a server: each step waits for the previous one.
resource pgExtensions 'Microsoft.DBforPostgreSQL/flexibleServers/configurations@2025-08-01' = if (deployDb) {
  parent: pg
  name: 'azure.extensions'
  properties: {
    value: 'BTREE_GIN,CITEXT,LTREE,PG_TRGM,PGCRYPTO,VECTOR'
    source: 'user-override'
  }
}
resource pgDatabase 'Microsoft.DBforPostgreSQL/flexibleServers/databases@2025-08-01' = if (deployDb) {
  parent: pg
  name: 'agentcore'
  properties: {
    charset: 'UTF8'
    collation: 'en_US.utf8'
  }
  dependsOn: [
    pgExtensions
  ]
}
resource pgAzure 'Microsoft.DBforPostgreSQL/flexibleServers/firewallRules@2025-08-01' = if (deployDb) {
  parent: pg
  name: 'AllowAzureServices'
  properties: {
    startIpAddress: '0.0.0.0'
    endIpAddress: '0.0.0.0'
  }
  dependsOn: [
    pgDatabase
  ]
}
resource pgClient 'Microsoft.DBforPostgreSQL/flexibleServers/firewallRules@2025-08-01' = if (deployDb && !empty(clientIp)) {
  parent: pg
  name: 'deploying-machine'
  properties: {
    startIpAddress: clientIp
    endIpAddress: clientIp
  }
  dependsOn: [
    pgAzure
  ]
}

// ----------------------------------------------------------------------------- container apps and jobs
var appSpecs = filter(apps, a => a.kind == 'app')
var jobSpecs = filter(apps, a => a.kind == 'job')

resource containerApps 'Microsoft.App/containerApps@2025-07-01' = [for a in (deployApps ? appSpecs : []): {
  name: a.name
  location: location
  identity: {
    type: 'UserAssigned'
    userAssignedIdentities: {
      '${identityOf[a.identity]}': {}
    }
  }
  properties: {
    environmentId: env.id
    workloadProfileName: 'Consumption'
    configuration: {
      activeRevisionsMode: 'Single'
      ingress: a.port > 0 ? {
        external: a.external
        targetPort: a.port
        allowInsecure: !a.external
        transport: 'auto'
      } : null
      registries: [
        {
          server: acr.properties.loginServer
          identity: identityOf[a.identity]
        }
      ]
      secrets: [for s in a.secrets: {
        name: s.name
        keyVaultUrl: '${sharedVaultUri}secrets/${s.kvSecret}'
        identity: identityOf[a.identity]
      }]
    }
    template: {
      containers: [
        {
          name: 'main'
          image: '${acr.properties.loginServer}/${a.image}'
          args: a.args
          env: a.env
          resources: {
            cpu: json(a.cpu)
            memory: a.memory
          }
          volumeMounts: a.helixVar ? [
            {
              volumeName: 'helix-var'
              mountPath: '/mnt/helix-var'
            }
          ] : []
        }
      ]
      scale: {
        minReplicas: a.min
        maxReplicas: a.max
      }
      volumes: a.helixVar ? [
        {
          name: 'helix-var'
          storageType: 'AzureFile'
          storageName: envStorage.name
        }
      ] : []
    }
  }
  dependsOn: [
    acrGrants
    shared
  ]
}]

resource jobs 'Microsoft.App/jobs@2025-07-01' = [for j in (deployApps ? jobSpecs : []): {
  name: j.name
  location: location
  identity: {
    type: 'UserAssigned'
    userAssignedIdentities: {
      '${identityOf[j.identity]}': {}
    }
  }
  properties: {
    environmentId: env.id
    workloadProfileName: 'Consumption'
    configuration: {
      triggerType: 'Manual'
      replicaTimeout: 1800
      replicaRetryLimit: 0
      manualTriggerConfig: {
        parallelism: 1
        replicaCompletionCount: 1
      }
      registries: [
        {
          server: acr.properties.loginServer
          identity: identityOf[j.identity]
        }
      ]
      secrets: [for s in j.secrets: {
        name: s.name
        keyVaultUrl: '${sharedVaultUri}secrets/${s.kvSecret}'
        identity: identityOf[j.identity]
      }]
    }
    template: {
      containers: [
        {
          name: 'main'
          image: '${acr.properties.loginServer}/${j.image}'
          args: j.args
          env: j.env
          resources: {
            cpu: json(j.cpu)
            memory: j.memory
          }
        }
      ]
    }
  }
  dependsOn: [
    acrGrants
    shared
  ]
}]

output platformIdentity object = {
  clientId: platformId.properties.clientId
  principalId: platformId.properties.principalId
}
output agentfabricIdentity object = {
  clientId: afId.properties.clientId
  principalId: afId.properties.principalId
}
output envDomain string = env.properties.defaultDomain
output pgHost string = deployDb ? pg!.properties.fullyQualifiedDomainName : ''
output helixFilesAccount string = helixFiles.name
