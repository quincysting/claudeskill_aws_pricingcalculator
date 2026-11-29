# Coverage of frequently used services

Generated from `tests/conformance/cases.json.gz` (calculator.aws bundle 42c3e45d, captured 2026-11-29).
Every case was priced by the live calculator and by `calc_price.py`: identical cost (every key, to the
cent) and status. *Cases* counts recorded estimates the service appears in (group services: the group
plus its sub-services).

| Area | Service | Cases | Regions | Structure |
|---|---|---|---|---|
| Compute | Amazon EC2 (`ec2Enhancement`) | 390 | 5 | 1 template(s) |
| Compute | AWS Fargate (`awsFargate`) | 14 | 4 | 1 template(s) |
| Compute | AWS Lambda (`aWSLambda`) | 18 | 4 | 2 template(s) |
| Compute | Amazon EKS (`awsEks`) | 14 | 4 | 1 template(s) |
| Compute | Amazon Elastic Container Registry (`amazonElasticContainerRegistry`) | 24 | 5 | 1 template(s) |
| Compute | AWS Elastic Disaster Recovery (`awsElasticDisasterRecovery`) | 38 | 4 | group of 2 |
| Compute | AWS Application Migration Service (`awsApplicationMigrationSvc`) | 14 | 4 | 1 template(s) |
| Storage | Amazon Elastic Block Store (EBS) (`amazonElasticBlockStore`) | 14 | 4 | 1 template(s) |
| Storage | Amazon Simple Storage Service (S3) (`amazonSimpleStorageServiceGroup`) | 168 | 4 | group of 16 |
| Storage | Amazon Elastic File System (EFS) (`amazonEFS`) | 18 | 4 | 2 template(s) |
| Storage | Amazon FSx for Windows File Server (`amazonFSx`) | 18 | 4 | 2 template(s) |
| Storage | AWS Backup (`awsBackup`) | 144 | 4 | group of 15 |
| Storage | AWS Storage Gateway (`aWSStorageGateway`) | 36 | 5 | 4 template(s) |
| Storage | AWS Transfer Family (`aWSTransferForSFTP`) | 79 | 4 | group of 5 |
| Databases | Amazon RDS for MySQL (`amazonRDSMySQLDB`) | 11 | 4 | 1 template(s) |
| Databases | Amazon RDS for PostgreSQL (`amazonRDSPostgreSQLDB`) | 11 | 4 | 1 template(s) |
| Databases | Amazon RDS for SQL server (`amazonRDSForSQLServer`) | 11 | 4 | 1 template(s) |
| Databases | Amazon RDS for Oracle (`amazonRdsForOracle`) | 11 | 4 | 1 template(s) |
| Databases | Amazon RDS for MariaDB (`amazonRDSMariaDB`) | 11 | 4 | 1 template(s) |
| Databases | Amazon Aurora MySQL-Compatible (`amazonAuroraMySQLCompatible`) | 19 | 4 | 3 template(s) |
| Databases | Amazon Aurora PostgreSQL-Compatible DB (`amazonRDSAuroraPostgreSQLCompatibleDB`) | 19 | 4 | 3 template(s) |
| Databases | Amazon DynamoDB (`amazonDynamoDb`) | 89 | 4 | group of 8 |
| Databases | Amazon ElastiCache (`amazonElastiCache`) | 11 | 4 | 1 template(s) |
| Databases | Amazon DocumentDB (with MongoDB compatibility) (`amazonDocumentDB`) | 15 | 4 | 2 template(s) |
| Databases | Amazon Redshift (`amazonRedshift`) | 15 | 4 | 2 template(s) |
| Databases | AWS Database Migration Service (`awsDatabaseMigrationService`) | 15 | 4 | 2 template(s) |
| Networking | Amazon Virtual Private Cloud (VPC) (`amazonVirtualPrivateCloud`) | 163 | 4 | group of 13 |
| Networking | Network Address Translation (NAT) Gateway (`networkAddressTranslationNatGatewayVpc`) | 17 | 4 | 1 template(s) |
| Networking | Transit Gateway (`transitGatewayVpc`) | 15 | 4 | 1 template(s) |
| Networking | VPN Connection (`vpnConnectionVpc`) | 17 | 4 | 1 template(s) |
| Networking | AWS PrivateLink (`awsPrivateLinkVpc`) | 15 | 4 | 1 template(s) |
| Networking | Elastic Load Balancing (`elasticLoadBalancing`) | 82 | 4 | group of 4 |
| Networking | Application Load Balancer (`applicationLoadBalancer`) | 25 | 4 | 2 template(s) |
| Networking | Network Load Balancer (`networkLoadBalancer`) | 19 | 4 | 1 template(s) |
| Networking | Amazon CloudFront (`amazonCloudFront`) | 18 | 4 | 2 template(s) |
| Networking | Amazon Route 53 (`amazonRoute53`) | 14 | 4 | 1 template(s) |
| Networking | AWS Direct Connect (`awsDirectConnect`) | 11 | 4 | 1 template(s) |
| Networking | AWS Data Transfer (`aWSDataTransfer`) | 24 | 6 | 1 template(s) |
| Networking | AWS Network Firewall (`amazonNetworkFirewall`) | 14 | 4 | 1 template(s) |
| Security & management | AWS Key Management Service (`awsKeyManagementService`) | 14 | 4 | 1 template(s) |
| Security & management | AWS Secrets Manager (`awsSecretsManager`) | 14 | 4 | 1 template(s) |
| Security & management | AWS Web Application Firewall (WAF) (`awsWebApplicationFirewall`) | 14 | 4 | 1 template(s) |
| Security & management | AWS Shield (`awsShield`) | 14 | 4 | 1 template(s) |
| Security & management | Amazon GuardDuty (`amazonGuardDuty`) | 14 | 4 | 1 template(s) |
| Security & management | AWS Security Hub (`awsSecurityHub`) | 14 | 4 | 1 template(s) |
| Security & management | Amazon Inspector (`amazonInspector`) | 14 | 4 | 1 template(s) |
| Security & management | AWS Config (`awsConfig`) | 14 | 4 | 1 template(s) |
| Security & management | AWS CloudTrail (`awsCloudTrail`) | 14 | 4 | 1 template(s) |
| Security & management | Amazon CloudWatch (`amazonCloudWatch`) | 14 | 4 | 1 template(s) |
| Security & management | AWS Systems Manager (`awsSystemsManager`) | 121 | 4 | group of 8 |
| Security & management | AWS Directory Service (`aWSDirectoryService`) | 19 | 4 | 3 template(s) |
| Security & management | Amazon Cognito (`amazonCognito`) | 22 | 4 | 3 template(s) |
| Analytics & integration | Amazon OpenSearch Service (`amazonElasticsearchService`) | 19 | 4 | 3 template(s) |
| Analytics & integration | AWS Glue (`awsGlue`) | 95 | 4 | group of 9 |
| Analytics & integration | Amazon Athena (`amazonAthena`) | 14 | 4 | 1 template(s) |
| Analytics & integration | Amazon Kinesis Data Streams (`amazonKinesisDataStreams`) | 22 | 4 | 3 template(s) |
| Analytics & integration | Amazon Managed Streaming for Apache Kafka (MSK) (`amazonManagedStreamingForApacheKafkaMsk`) | 19 | 4 | 3 template(s) |
| Analytics & integration | Amazon Simple Queue Service (SQS) (`amazonSimpleQueueService`) | 24 | 6 | 1 template(s) |
| Analytics & integration | Amazon Simple Notification Service (SNS) (`amazonSimpleNotificationService`) | 48 | 4 | group of 2 |
| Analytics & integration | AWS Step Functions (`awsStepFunctions`) | 38 | 4 | group of 2 |
| Analytics & integration | Amazon EventBridge (`amazonEventBridge`) | 14 | 4 | 1 template(s) |
| Analytics & integration | Amazon MQ (`amazonMQ`) | 28 | 6 | 2 template(s) |
| Analytics & integration | Amazon API Gateway (`amazonApiGateway`) | 14 | 4 | 1 template(s) |
| Analytics & integration | Amazon QuickSight (`amazonQuickSight`) | 46 | 4 | group of 2 |
| End-user & AI | WorkSpaces Personal (`amazonWorkspaces`) | 10 | 4 | 1 template(s) |
| End-user & AI | Amazon Bedrock (`amazonBedrock`) | 93 | 4 | group of 13 |

## Not supported (refused, never guessed)

| What | Why | What to do |
|---|---|---|
| EC2 Dedicated Instances (tenancy `dedicated`) | the calculator charges one $2/h per-region fee across all dedicated services and moves it between them in estimate order | Shared tenancy or Dedicated Hosts if that is the design; otherwise `--allow-unpriced` and say so |
| Windows Server / SQL Server on EC2 calculator (`windowsWorkloads`) | a separate calculator (machine cards, its own instance and licensing maths) | price the same instances with Amazon EC2 + EBS |
| AWS Support plans (estimate `support`) | not built by the skill yet | add Support in the calculator after opening the link |

## Estimates the calculator can't load

Found live: a Dedicated Host Standard RI after a non-Standard Dedicated Host service with the same
region, term and payment makes calculator.aws drop the whole estimate (the link opens empty).
`calc_price.py` reports this as `loadErrors` and `calc_save.py` refuses to upload; see
[determinism.md](determinism.md).
