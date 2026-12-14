import { execFileSync } from 'child_process';
import * as fs from 'fs';
import * as path from 'path';
import { CfnOutput, Duration, RemovalPolicy, Stack } from 'aws-cdk-lib';
import * as apigw from 'aws-cdk-lib/aws-apigateway';
import * as agentcore from 'aws-cdk-lib/aws-bedrockagentcore';
import * as dynamodb from 'aws-cdk-lib/aws-dynamodb';
import * as ec2 from 'aws-cdk-lib/aws-ec2';
import * as iam from 'aws-cdk-lib/aws-iam';
import * as lambda from 'aws-cdk-lib/aws-lambda';
import * as logs from 'aws-cdk-lib/aws-logs';
import * as secretsmanager from 'aws-cdk-lib/aws-secretsmanager';
import type { AgentCoreRuntime } from '@aws/agentcore-cdk';
import { Construct, IConstruct } from 'constructs';
import { parse as parseYaml } from 'yaml';

export interface GatewaySampleProps {
  /** The AgentCore project name, used to name resources. */
  readonly projectName: string;
  /** The folder that holds agentcore/, app/ and lambdas/. */
  readonly projectRoot: string;
}

/** The git proxy Lambda's code, with a pyproject.toml for its dependencies. */
const GIT_PROXY_DIR = path.join('lambdas', 'git_proxy');

/** The actions a runtime needs to run Code Interpreter sessions. */
const CODE_INTERPRETER_ACTIONS = [
  'bedrock-agentcore:StartCodeInterpreterSession',
  'bedrock-agentcore:StopCodeInterpreterSession',
  'bedrock-agentcore:GetCodeInterpreterSession',
  'bedrock-agentcore:ListCodeInterpreterSessions',
  'bedrock-agentcore:InvokeCodeInterpreter',
];

/**
 * What 04-gateway needs that agentcore.json cannot describe. The DevTools gateway and its CI and Tracker targets are
 * in agentcore.json and built by the CLI; this construct adds:
 *
 * - A private network for the sandbox: a VPC with two private subnets and no route to the internet. The only way
 *   out is an execute-api interface endpoint.
 * - The sandbox: a custom Code Interpreter in VPC mode, in those subnets.
 * - The git broker: a private REST API that accepts calls only from that endpoint, in front of the git proxy
 *   Lambda, plus the job credential table the proxy reads.
 */
export class GatewaySample extends Construct {
  readonly api: apigw.RestApi;
  readonly table: dynamodb.Table;
  readonly sandbox: agentcore.CfnCodeInterpreterCustom;
  private readonly apiCredential: string;

  constructor(scope: Construct, id: string, props: GatewaySampleProps) {
    super(scope, id);
    const stack = Stack.of(this);
    const { projectName, projectRoot } = props;
    const resources = parseYaml(fs.readFileSync(path.join(projectRoot, 'app', 'devagent', 'resources.yaml'), 'utf-8'));
    const github = resources.github as { app_secret_name: string; api_credential: string };
    const zoneIds = resources.network.availability_zone_ids as string[];
    this.apiCredential = github.api_credential;

    // -- private network --------------------------------------------------------------------------------------
    const vpcCidr = '10.40.0.0/16';
    const vpc = new ec2.CfnVPC(this, 'Vpc', {
      cidrBlock: vpcCidr,
      enableDnsHostnames: true,
      enableDnsSupport: true,
      tags: [{ key: 'Name', value: `${projectName}-sandbox` }],
    });
    // Subnets are placed by zone ID, because the zone names map to different IDs in each account. There is no
    // internet gateway and no NAT gateway, so the main route table only routes inside the VPC.
    const subnets = zoneIds.map(
      (zoneId, i) =>
        new ec2.CfnSubnet(this, `Subnet${i}`, {
          vpcId: vpc.ref,
          cidrBlock: `10.40.${i}.0/24`,
          availabilityZoneId: zoneId,
          tags: [{ key: 'Name', value: `${projectName}-sandbox-${zoneId}` }],
        })
    );
    const vpcRef = ec2.Vpc.fromVpcAttributes(this, 'VpcRef', {
      vpcId: vpc.ref,
      availabilityZones: subnets.map(s => s.attrAvailabilityZone),
    });
    const sandboxSg = new ec2.SecurityGroup(this, 'SandboxSg', {
      vpc: vpcRef,
      description: 'Code Interpreter sandbox: outbound HTTPS to the execute-api endpoint only',
      allowAllOutbound: false,
    });
    const endpointSg = new ec2.SecurityGroup(this, 'EndpointSg', {
      vpc: vpcRef,
      description: 'execute-api endpoint: HTTPS from the sandbox only',
      allowAllOutbound: false,
    });
    // An address range, not the endpoint's security group: a rule that names another group is written as a
    // separate resource, and a group with no inline egress rule keeps EC2's default allow-all rule. Inside this VPC
    // the only HTTPS listeners are the endpoint's network interfaces.
    sandboxSg.addEgressRule(ec2.Peer.ipv4(vpcCidr), ec2.Port.tcp(443), 'git over HTTPS to the private API');
    endpointSg.addIngressRule(sandboxSg, ec2.Port.tcp(443), 'git over HTTPS from the sandbox');
    const endpoint = new ec2.CfnVPCEndpoint(this, 'ExecuteApiEndpoint', {
      vpcId: vpc.ref,
      serviceName: `com.amazonaws.${stack.region}.execute-api`,
      vpcEndpointType: 'Interface',
      subnetIds: subnets.map(s => s.ref),
      securityGroupIds: [endpointSg.securityGroupId],
      privateDnsEnabled: true,
    });

    // -- the sandbox ------------------------------------------------------------------------------------------
    this.sandbox = new agentcore.CfnCodeInterpreterCustom(this, 'Sandbox', {
      name: `${projectName}_sandbox`,
      description: 'devagent sandbox: VPC mode, no internet, git only through the private proxy',
      networkConfiguration: {
        networkMode: 'VPC',
        vpcConfig: { subnets: subnets.map(s => s.ref), securityGroups: [sandboxSg.securityGroupId] },
      },
    });

    // -- the git broker ---------------------------------------------------------------------------------------
    this.table = new dynamodb.Table(this, 'JobCredentials', {
      partitionKey: { name: 'credential_hash', type: dynamodb.AttributeType.STRING },
      billingMode: dynamodb.BillingMode.PAY_PER_REQUEST,
      timeToLiveAttribute: 'expires_at',
      removalPolicy: RemovalPolicy.DESTROY,
    });
    const appSecret = secretsmanager.Secret.fromSecretNameV2(this, 'GitHubAppSecret', github.app_secret_name);

    const proxyFn = new lambda.Function(this, 'GitProxy', {
      runtime: lambda.Runtime.PYTHON_3_13,
      architecture: lambda.Architecture.ARM_64,
      code: pythonCode(path.join(projectRoot, GIT_PROXY_DIR), lambda.Runtime.PYTHON_3_13),
      handler: 'git_proxy.handler',
      memorySize: 512,
      description: 'Checks job credentials and pushed refs, then forwards git to GitHub with an App token',
      timeout: Duration.seconds(28),
      environment: { GITHUB_APP_SECRET: github.app_secret_name, JOB_CREDENTIALS_TABLE: this.table.tableName },
      logGroup: new logs.LogGroup(this, 'GitProxyLogs', {
        retention: logs.RetentionDays.ONE_WEEK,
        removalPolicy: RemovalPolicy.DESTROY,
      }),
    });
    this.table.grant(proxyFn, 'dynamodb:GetItem');
    appSecret.grantRead(proxyFn);

    this.api = new apigw.RestApi(this, 'GitProxyApi', {
      restApiName: `${projectName}-git-proxy`,
      description: 'Private git endpoint for the devagent sandbox',
      endpointConfiguration: {
        types: [apigw.EndpointType.PRIVATE],
        vpcEndpoints: [
          ec2.InterfaceVpcEndpoint.fromInterfaceVpcEndpointAttributes(this, 'EndpointRef', {
            vpcEndpointId: endpoint.ref,
            port: 443,
          }),
        ],
      },
      policy: new iam.PolicyDocument({
        statements: [
          new iam.PolicyStatement({
            principals: [new iam.AnyPrincipal()],
            actions: ['execute-api:Invoke'],
            resources: ['execute-api:/*'],
            conditions: { StringEquals: { 'aws:SourceVpce': endpoint.ref } },
          }),
        ],
      }),
      binaryMediaTypes: ['*/*'],
      cloudWatchRole: false,
      deployOptions: { stageName: 'git', throttlingRateLimit: 20, throttlingBurstLimit: 40 },
    });
    this.api.root.addProxy({ defaultIntegration: new apigw.LambdaIntegration(proxyFn), anyMethod: true });

    new CfnOutput(this, 'GitProxyUrl', { value: this.api.url });
    new CfnOutput(this, 'CodeInterpreterId', { value: this.sandbox.attrCodeInterpreterId });
    new CfnOutput(this, 'JobCredentialsTable', { value: this.table.tableName });
    new CfnOutput(this, 'SandboxVpcId', { value: vpc.ref });
  }

  /** Let a runtime use the sandbox and the credential table, and tell it their IDs and the proxy's URL. */
  connectRuntime(runtime: AgentCoreRuntime): void {
    runtime.addEnvironmentVariable('GIT_PROXY_URL', this.api.url);
    runtime.addEnvironmentVariable('JOB_CREDENTIALS_TABLE', this.table.tableName);
    runtime.addEnvironmentVariable('CODE_INTERPRETER_ID', this.sandbox.attrCodeInterpreterId);
    runtime.grant(CODE_INTERPRETER_ACTIONS, [this.sandbox.attrCodeInterpreterArn]);
    runtime.grant(['dynamodb:PutItem', 'dynamodb:DeleteItem'], [this.table.tableArn]);
  }

  /**
   * Make every gateway target that uses the GitHub API credential send it as `Authorization: Bearer <token>`,
   * which GitHub requires. The CLI writes API key targets with the header `x-api-key` and no prefix, and its schema
   * has no setting for either; CloudFormation has both.
   */
  sendGitHubTokenAsBearer(scope: IConstruct, credentials?: Record<string, { credentialProviderArn: string }>): void {
    const providerArn = credentials?.[this.apiCredential]?.credentialProviderArn;
    if (!providerArn) {
      return;
    }
    for (const child of scope.node.findAll()) {
      if (!(child instanceof agentcore.CfnGatewayTarget)) {
        continue;
      }
      // The CLI's constructs set this property lazily, so read it resolved.
      const configs = (Stack.of(child).resolve(child.credentialProviderConfigurations) ?? []) as {
        credentialProvider?: { apiKeyCredentialProvider?: { providerArn?: string } };
      }[];
      configs.forEach((config, i) => {
        if (config.credentialProvider?.apiKeyCredentialProvider?.providerArn === providerArn) {
          const at = `CredentialProviderConfigurations.${i}.CredentialProvider.ApiKeyCredentialProvider`;
          child.addPropertyOverride(`${at}.CredentialParameterName`, 'Authorization');
          child.addPropertyOverride(`${at}.CredentialPrefix`, 'Bearer');
        }
      });
    }
  }
}

/**
 * A Python Lambda's code with the dependencies from its folder's pyproject.toml, built for ARM64. CDK bundles it
 * with uv on this machine, or in the runtime's bundling image when uv is not installed.
 */
function pythonCode(folder: string, runtime: lambda.Runtime): lambda.Code {
  return lambda.Code.fromAsset(folder, {
    exclude: ['**/__pycache__', '**/*.pyc'],
    bundling: {
      image: runtime.bundlingImage,
      command: ['bash', '-c', 'pip install --no-cache-dir --target /asset-output . && cp *.py /asset-output'],
      local: {
        tryBundle(outputDir: string): boolean {
          try {
            execFileSync('uv', ['--version'], { stdio: 'ignore' });
          } catch {
            return false;
          }
          execFileSync(
            'uv',
            ['pip', 'install', '--quiet', '--target', outputDir, '--python-platform', 'aarch64-manylinux2014',
              '--python-version', runtime.name.replace('python', ''), '--only-binary', ':all:', '-r', 'pyproject.toml'],
            { cwd: folder, stdio: 'inherit' }
          );
          for (const file of fs.readdirSync(folder).filter(f => f.endsWith('.py'))) {
            fs.copyFileSync(path.join(folder, file), path.join(outputDir, file));
          }
          return true;
        },
      },
    },
  });
}
