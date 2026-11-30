export class AgentBusyError extends Error {
  constructor() {
    super("Agent already has an active run");
    this.name = "AgentBusyError";
  }
}

export class ModelError extends Error {
  readonly status: number | undefined;

  constructor(message: string, status?: number) {
    super(message);
    this.name = "ModelError";
    this.status = status;
  }
}
