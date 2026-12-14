import { AgentCoreApplication, type AgentCoreApplicationProps } from '@aws/agentcore-cdk';
import { Stack, type StackProps } from 'aws-cdk-lib';
import { Construct } from 'constructs';
import { GatewaySample } from './gateway-sample';

export interface AgentCoreStackProps extends StackProps {
  /** Props for the AgentCore application, produced by transformAgentCoreJson from agentcore/agentcore.json. */
  application: AgentCoreApplicationProps;
}

/**
 * The stack the AgentCore CLI deploys. Everything declared in agentcore/agentcore.json is
 * created by the AgentCoreApplication construct. Add your own resources below it and wire
 * them to your runtimes and harnesses through the application's accessors.
 */
export class AgentCoreStack extends Stack {
  public readonly application: AgentCoreApplication;

  constructor(scope: Construct, id: string, props: AgentCoreStackProps) {
    super(scope, id, props);
    this.application = new AgentCoreApplication(this, 'Application', props.application);

    // 04-gateway: the sandbox's private network, the VPC-mode sandbox and the git broker. See gateway-sample.ts.
    const sample = new GatewaySample(this, 'GatewaySample', {
      projectName: props.application.spec.name,
      projectRoot: props.application.projectRoot,
    });
    for (const runtime of this.application.runtimes.values()) {
      sample.connectRuntime(runtime);
    }
    // GitHub needs its API token as Authorization: Bearer, not the CLI's x-api-key.
    sample.sendGitHubTokenAsBearer(this, props.application.credentials);
  }
}
