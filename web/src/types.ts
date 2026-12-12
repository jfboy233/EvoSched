export type Resources = { cpu_cores: number; memory_mib: number; gpu_count: number };
export type GPU = {
  uuid: string; name: string; memory_total_mib: number; memory_used_mib: number;
  utilization_percent: number | null; allocatable: boolean;
};
export type Node = {
  node_id: string; name: string; executor: "docker" | "mock"; online: boolean; ready: boolean;
  last_seen: number; error: string | null; reserved_cpu_cores: number;
  reserved_memory_mib: number; reserved_gpu_uuids: string[];
  resources: {
    cpu_total_cores: number; cpu_percent: number; memory_total_mib: number;
    memory_available_mib: number; gpus: GPU[];
  };
};
export type Image = { id: string; name: string; reference: string; description: string; created_at: number };
export type FileItem = { id: string; name: string; size_bytes: number; sha256: string; created_at: number; job_id: string | null };
export type Job = {
  id: string; name: string; image_id: string; image_reference: string; command: string; resources: Resources;
  executor: "docker" | "mock"; status: string; created_at: number; updated_at: number; node_id: string | null;
  allocation_id: string | null; gpu_uuids: string[]; exit_code: number | null; error: string | null;
  queue_reason: string | null; node_online: boolean | null; input_file_ids: string[];
};
export type Event = {
  id: number; at: number; type: string; job_id: string | null; node_id: string | null;
  allocation_id: string | null; payload: Record<string, unknown>;
};
