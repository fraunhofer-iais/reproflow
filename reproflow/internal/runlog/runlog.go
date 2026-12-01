package runlog

import (
	"crypto/rand"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"reproflow/internal/netrec"
	"reproflow/internal/service"
	"time"
)

const (
	SchemaVersion    = "v0.1"
	ReproflowVersion = "0.0.1" // bump as needed

	defaultTimeFormat = "20060102T150405Z"
)

// ----- Types -----

type TargetKind string

const (
	TargetKindFlake  TargetKind = "flake"
	TargetKindBinary TargetKind = "binary"
	TargetKindImage  TargetKind = "image"
)

type Target struct {
	Kind TargetKind `json:"kind"`

	Flake  *FlakeTarget  `json:"flake,omitempty"`
	Binary *BinaryTarget `json:"binary,omitempty"`
	Image  *ImageTarget  `json:"image,omitempty"`
}

type FlakeTarget struct {
	UserFlakeRef     string `json:"user_flakeref"`
	ResolvedFlakeRef string `json:"resolved_flakeref"`

	// Local flake support:
	LocalFlakePath      string `json:"local_flake_path,omitempty"`
	FlakeHash           string `json:"flake_hash,omitempty"`
	LocalSourceIdentity string `json:"local_source_identity,omitempty"`
	LocalSourceMode     string `json:"local_source_mode,omitempty"`

	// Future: pinned git commit, lockfile hash, etc.
	GitURL   string `json:"git_url,omitempty"`
	GitRev   string `json:"git_rev,omitempty"`
	LockHash string `json:"lock_hash,omitempty"`
}

type BinaryTarget struct {
	Path      string `json:"path"`       // path that was executed
	Hash      string `json:"hash"`       // e.g. sha256 of file content
	SizeBytes int64  `json:"size_bytes"` // optional, for extra sanity
	// optional: mtime, owner, etc.
}

type ImageTarget struct {
	Ref     string `json:"ref"`     // e.g. repo/name:tag or repo/name@sha256:...
	Digest  string `json:"digest"`  // sha256:... digest
	Runtime string `json:"runtime"` // e.g. "docker", "podman"
	// For container runs of compiled projects (`reproflow sail`).
	Node       string `json:"node,omitempty"`
	ProjectDir string `json:"project_dir,omitempty"`
	SpecDigest string `json:"spec_digest,omitempty"`
	// optional: platform, config digest, etc.
}

type ExecutorInfo struct {
	Name    string `json:"name"`
	Version string `json:"version,omitempty"`
	Path    string `json:"path,omitempty"`
	Hash    string `json:"hash,omitempty"`
}

type RunLog struct {
	SchemaVersion    string    `json:"schema_version"`
	ReproflowVersion string    `json:"reproflow_version"`
	RunID            string    `json:"run_id"`
	CreatedAt        time.Time `json:"created_at"`
	DurationSeconds  float64   `json:"duration_seconds"`
	Status           string    `json:"status"`

	Target     Target        `json:"target"`
	Executor   *ExecutorInfo `json:"executor,omitempty"`
	Invocation Invocation    `json:"invocation"`
	Platform   Platform      `json:"platform"`
	Profiling  *Profiling    `json:"profiling,omitempty"`
	IO         IO            `json:"io"`
	Exit       ExitInfo      `json:"exit"`

	// What the app applied in-process (written by the runtime addon, if it is called).
	RuntimeReport *RuntimeReport `json:"runtime_report,omitempty"`

	// baseline | overridden | inherited_host_env
	Reproducibility string   `json:"reproducibility,omitempty"`
	Warnings        []string `json:"warnings,omitempty"`

	RerunOf string `json:"rerun_of,omitempty"`

	// The node's bound artifacts: where they were and their fingerprints
	// (inputs before the run, outputs after it).
	Artifacts map[string]ArtifactRecord `json:"artifacts,omitempty"`
	// Reruns: per artifact, identical | differs | not_comparable vs. the replayed run.
	ArtifactComparison map[string]string `json:"artifact_comparison,omitempty"`
	// The node's HTTP(S) traffic, if it went through the network recorder.
	Network *Network `json:"network,omitempty"`
	// A service node run by `reproflow serve`: gateway, readiness, identity.
	Service *ServiceRun `json:"service,omitempty"`
	// The services a client node used, by name (see docs/service_nodes.md).
	Services map[string]*ServiceUse `json:"services,omitempty"`
	// Files the run wrote in its working directory outside its declared
	// artifacts, per top-level directory: "./chroma_db/ (new, 12 files, 3.4 MB)".
	UndeclaredWrites []string `json:"undeclared_writes,omitempty"`
}

// ArtifactRecord is one artifact of a run.
type ArtifactRecord struct {
	Role    string `json:"role"` // input | output
	Kind    string `json:"kind,omitempty"`
	Binding string `json:"binding,omitempty"` // e.g. arg:--out-dir/model.npy
	Path    string `json:"path,omitempty"`
	// ok | missing | stale (output not rewritten by the run) | unresolved (no
	// path: argument not passed, no default) | unbound | not_on_host | error
	Status      string `json:"status"`
	Strategy    string `json:"strategy,omitempty"`
	Fingerprint string `json:"fingerprint,omitempty"`
	// Pinned remote inputs: where they come from (status "pinned").
	Source string `json:"source,omitempty"`
	// State (role "state", an artifact the node reads and writes): its
	// fingerprint before the run, and Nix store snapshots of both states.
	Before         string `json:"before,omitempty"`
	BeforeSnapshot string `json:"before_snapshot,omitempty"`
	Snapshot       string `json:"snapshot,omitempty"`
	Files          int    `json:"files,omitempty"`
	Bytes          int64  `json:"bytes,omitempty"`
	Error          string `json:"error,omitempty"`
}

type Invocation struct {
	Args             []string `json:"arguments"`
	WorkingDirectory string   `json:"working_directory"`

	// Environment that the child process (nix) actually saw
	Environment map[string]string `json:"environment,omitempty"`

	// Host env the node inherited. Only recorded in inherit mode, where it is an
	// input of the run (in repro mode the node starts from an empty env).
	// Values of credential-like names are replaced by "<masked>".
	HostEnvironment       map[string]string `json:"host_environment,omitempty"`
	HostEnvironmentMasked []string          `json:"host_environment_masked,omitempty"`
	// Masked variables a rerun took from the current shell instead of the runlog.
	HostEnvironmentFromRerunShell []string `json:"host_environment_from_rerun_shell,omitempty"`

	// Who assembled the node's env: "node" (compiled node, hermetic) or
	// "executor (legacy)" for nodes not compiled with `reproflow compile`.
	NodeEnvAssembly string `json:"node_env_assembly,omitempty"`
	// Host facts the node declares it needs (their names, as the plugin states them).
	HostRequirements []string `json:"host_requirements,omitempty"`
	// What the run found on the host for each of them.
	HostRequirementChecks []HostRequirementCheck `json:"host_requirement_checks,omitempty"`
	// Runlogs before host_requirement_checks (read only, never written).
	HostNvidiaDriver *HostDriver `json:"host_nvidia_driver,omitempty"`
	// Credential-like values are masked; these salted, slow fingerprints let a
	// replay check it got the same values without revealing them.
	CredentialSalt         string            `json:"credential_salt,omitempty"`
	CredentialFingerprints map[string]string `json:"credential_fingerprints,omitempty"`
	// The node's cache (its XDG_CACHE_HOME) and whether the run started cold or warm.
	NodeCache *NodeCache `json:"node_cache,omitempty"`
	// Overrides that change a value the node itself sets.
	OverrideWarnings []string `json:"override_warnings,omitempty"`
	// Values of env options the node declares (set via --env; not overrides).
	Options map[string]string `json:"options,omitempty"`
	// Container runs: the full container runtime invocation.
	ContainerArgs []string `json:"container_args,omitempty"`
	// Container runs: what was mounted (role out | input:NAME | state:NAME | output:NAME |
	// artifact-cache | node-cache) and the --docker-arg flags the user added.
	ContainerMounts []ContainerMount `json:"container_mounts,omitempty"`
	// Every parameter of the node's interface: its value and where it came from.
	Parameters         []Parameter `json:"parameters,omitempty"`
	ContainerUserFlags []string    `json:"container_user_flags,omitempty"`

	// Effective seed of the run and where it came from.
	Seed *SeedInfo `json:"seed,omitempty"`

	// Description of env overrides passed via reproflow CLI
	EnvConfig EnvConfig `json:"env_config,omitempty"`

	// "Logical" runtime environment as exported by the flake (runtimeEnv attribute)
	RuntimeEnv map[string]string `json:"runtime_env,omitempty"`

	// Profile-derived runtime policy resolved for the selected app.
	RuntimeProfile *RuntimeProfile `json:"runtime_profile,omitempty"`

	// Runtime adapter contributions applied by reproflow before execution.
	RuntimeAdapters []RuntimeAdapter `json:"runtime_adapters,omitempty"`
}

type EnvConfig struct {
	Mode        string            `json:"mode,omitempty"`          // repro | inherit
	EnvVars     map[string]string `json:"env_vars,omitempty"`      // from --env
	EnvFilePath string            `json:"env_file_path,omitempty"` // from --env-file
	EnvFileHash string            `json:"env_file_hash,omitempty"` // sha256 of env file
	// Parsed content of the env file, so a rerun does not depend on the file
	// still existing (credential-like values masked, filled from the rerun shell).
	EnvFileValues map[string]string `json:"env_file_values,omitempty"`
}

type Network struct {
	Mode        string `json:"mode"`                  // audit | record | replay | record-missing
	Recording   string `json:"recording,omitempty"`   // this run's recording (index.jsonl + blobs/)
	Source      string `json:"source,omitempty"`      // the recording a replay answered from
	Fingerprint string `json:"fingerprint,omitempty"` // sha256 of the recording's index
	netrec.Summary
}

type NodeCache struct {
	Path           string `json:"path"`
	EnvironmentKey string `json:"environment_key"`     // the cache belongs to this environment
	State          string `json:"state"`               // cold | warm (at the start of the run)
	Requested      string `json:"requested,omitempty"` // --cold
	Files          int    `json:"files,omitempty"`
	Bytes          int64  `json:"bytes,omitempty"`
}

type HostRequirementCheck struct {
	Name       string `json:"name"`
	Version    string `json:"version,omitempty"`   // "" if not found; "found" if found without a version
	Source     string `json:"source,omitempty"`    // where the version was read
	NeededBy   string `json:"needed_by,omitempty"` // e.g. "CUDA 12.6"
	MinVersion string `json:"min_version,omitempty"`
	Status     string `json:"status,omitempty"` // ok | below_recommended | too_old | found | not_found ("" if not checkable)
}

// HostDriver: older runlogs' host_nvidia_driver.
type HostDriver struct {
	Version    string `json:"version"`          // "" if none was found
	Source     string `json:"source,omitempty"` // /proc/driver/nvidia/version | nvidia-smi | libcuda.so path
	CUDA       string `json:"cuda,omitempty"`   // the CUDA version the node needs it for
	MinVersion string `json:"min_version,omitempty"`
	Status     string `json:"status,omitempty"` // ok | minor_version_compat | too_old | not_found
}

type RuntimeAdapter struct {
	Name    string            `json:"name"`
	Applied bool              `json:"applied"`
	Details map[string]string `json:"details,omitempty"`
}

type SeedInfo struct {
	Binding string `json:"binding"`         // env:NAME | arg:--flag
	Value   *int64 `json:"value,omitempty"` // nil if unset or not an integer
	Raw     string `json:"raw,omitempty"`   // the value as given, if it is not an integer
	Source  string `json:"source"`          // reproflow --seed | --env | host env | app arguments | spec default | unset
}

type RuntimeReport struct {
	Status   string          `json:"status"` // applied | not_applied
	Path     string          `json:"path,omitempty"`
	Report   json.RawMessage `json:"report,omitempty"`
	Warnings []string        `json:"warnings,omitempty"`
}

type RuntimeProfile struct {
	Name       string            `json:"name"`
	Frameworks []string          `json:"frameworks,omitempty"`
	Family     string            `json:"family,omitempty"`
	Level      string            `json:"level,omitempty"`
	Env        map[string]string `json:"env,omitempty"`
}

type Platform struct {
	System string `json:"system"`
}

type Profiling struct {
	CapturedIO *CapturedIOProfile `json:"captured_io,omitempty"`
	Resources  *ResourceProfile   `json:"resources,omitempty"`
	OutputDir  *StorageProfile    `json:"output_dir,omitempty"`
}

type CapturedIOProfile struct {
	StdoutBytes int `json:"stdout_bytes"`
	StderrBytes int `json:"stderr_bytes"`
}

type ResourceProfile struct {
	PeakRSSBytes       int64    `json:"peak_rss_bytes,omitempty"`
	PeakCPUPercent     float64  `json:"peak_cpu_percent,omitempty"`
	PeakGPUUtilPercent *float64 `json:"peak_gpu_util_percent,omitempty"`
	PeakGPUMemoryBytes *int64   `json:"peak_gpu_memory_bytes,omitempty"`
}

type StorageProfile struct {
	Path      string `json:"path,omitempty"`
	Exists    bool   `json:"exists"`
	FileCount int64  `json:"file_count,omitempty"`
	Bytes     int64  `json:"bytes,omitempty"`
}

type IO struct {
	Stdin  string `json:"stdin,omitempty"`
	Stdout string `json:"stdout"`
	Stderr string `json:"stderr"`
}

type Parameter struct {
	Name    string `json:"name"`
	Channel string `json:"channel"` // arg | env
	Flag    string `json:"flag,omitempty"`
	Type    string `json:"type,omitempty"`
	Role    string `json:"role,omitempty"`
	Value   string `json:"value,omitempty"`
	Source  string `json:"source"` // argument | environment | default | unset
	Masked  bool   `json:"masked,omitempty"`
}

type ContainerMount struct {
	Role      string `json:"role"`
	Host      string `json:"host"`
	Container string `json:"container"`
	ReadOnly  bool   `json:"read_only,omitempty"`
}

type ExitInfo struct {
	ExitCode int    `json:"exit_code"`
	Signal   string `json:"signal,omitempty"`
}

// ----- Helpers -----

// NewRunID returns a random hex string (32 chars) as a run ID.
// Uses crypto/rand, so no external deps.
func NewRunID() string {
	var b [16]byte
	if _, err := rand.Read(b[:]); err != nil {
		// Very unlikely; fall back to timestamp-based ID
		return "ts-" + time.Now().UTC().Format(defaultTimeFormat)
	}
	return hex.EncodeToString(b[:])
}

// DefaultRunLogFilename returns a timestamped filename, e.g.
//
//	20251127T121314Z.runlog.json
func DefaultRunLogFilename() string {
	return fmt.Sprintf("%s-%d.runlog.json", time.Now().UTC().Format(defaultTimeFormat), os.Getpid())
}

func WriteRunLog(path string, rl *RunLog) error {
	if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
		return fmt.Errorf("failed to create runlog directory: %w", err)
	}
	f, err := os.Create(path)
	if err != nil {
		return fmt.Errorf("failed to create runlog file: %w", err)
	}
	defer f.Close()

	enc := json.NewEncoder(f)
	enc.SetIndent("", "  ")
	if err := enc.Encode(rl); err != nil {
		return fmt.Errorf("failed to encode runlog JSON: %w", err)
	}
	return nil
}

func ReadRunLog(path string) (*RunLog, error) {
	f, err := os.Open(path)
	if err != nil {
		return nil, fmt.Errorf("failed to open runlog: %w", err)
	}
	defer f.Close()

	var rl RunLog
	if err := json.NewDecoder(f).Decode(&rl); err != nil {
		return nil, fmt.Errorf("failed to decode runlog JSON: %w", err)
	}
	return &rl, nil
}

// ServiceRun records a service node's run behind its gateway.
type ServiceRun struct {
	Listen       string            `json:"listen"`      // the gateway's address
	PortEnv      string            `json:"port_env"`    // the variable that got the service's own port
	Port         int               `json:"port"`        // the service's own port (127.0.0.1)
	ReadyCheck   string            `json:"ready_check"` // e.g. "http /health -> 200"
	ReadyAfterS  float64           `json:"ready_after_s,omitempty"`
	Ready        bool              `json:"ready"`
	IdentityMode string            `json:"identity_mode"` // published | off (--no-identity)
	Identity     string            `json:"identity,omitempty"`
	Document     *service.Document `json:"document,omitempty"`
	Requests     int               `json:"requests"` // forwarded by the gateway
	Stop         string            `json:"stop"`     // why it ended: requested (SIGINT), exited, not ready within Ns
}

// ServiceUse records one service a client run used.
type ServiceUse struct {
	Env            string            `json:"env"`
	Endpoint       string            `json:"endpoint,omitempty"`
	EndpointSource string            `json:"endpoint_source"` // --service | spec | reproflow serve | recording
	IdentityCheck  string            `json:"identity_check"`  // checked | off (...)
	Identity       string            `json:"identity,omitempty"`
	Document       *service.Document `json:"document,omitempty"`
	Pin            string            `json:"pin,omitempty"`
	PinStatus      string            `json:"pin_status,omitempty"` // match | mismatch (allowed)
	// Identities and instances seen in responses (more than one: the
	// service changed or restarted during the run).
	IdentitiesSeen []string `json:"identities_seen,omitempty"`
	InstancesSeen  []string `json:"instances_seen,omitempty"`
	// The traffic (mode, recording, fingerprint, summary); nil when off.
	Traffic      *Network `json:"traffic,omitempty"`
	RecordingOff string   `json:"recording_off,omitempty"` // why nothing was recorded
}
