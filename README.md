# OpenShift VM Memory Overcommitment Analyzer


This Python script analyzes memory overcommitment in OpenShift clusters by examining running VMs and their associated virt-launcher pods.

## Overview

The script connects to an OpenShift cluster using the current kubeconfig and:

1. Discovers all running VMs in the cluster
2. Finds their corresponding virt-launcher pods
3. Extracts memory information from both VM specs and pod resource requests
4. Calculates memory overcommitment ratios

## Memory Overcommitment Calculation

```
Overcommitment Ratio = (Guest Memory + Virt-Launcher Overhead) / Virt-Launcher Requested Memory
```

- **Ratio = 1.0x**: No overcommitment (100% - normal case)
- **Ratio > 1.0x**: Memory overcommitment is enabled (more memory exposed than requested)

## Prerequisites

- Python 3.7+
- Valid kubeconfig file with access to an OpenShift cluster
- KubeVirt installed in the cluster
- Running VMs to analyze

## Installation

1. Install dependencies:
```bash
pip install -r requirements.txt
```

2. Ensure you have a valid kubeconfig:
```bash
kubectl cluster-info
```

## Usage

### Basic Usage
```bash
python memory_overcommit_analyzer.py
```

### Filter by Namespace
```bash
python memory_overcommit_analyzer.py --namespace my-vm-namespace
```

## Output Explanation

The script provides two output modes:

**Normal mode (default):** Shows a clean summary with totals and cluster-wide information
**Debug mode:** Shows detailed per-VM table followed by summary

### Debug Mode
```bash
python memory_overcommit_analyzer.py --debug
```

Debug mode displays a detailed table with the following columns:

- **VM Name**: Name of the virtual machine
- **Namespace**: Kubernetes namespace containing the VM
- **Guest Mem**: Memory allocated to the guest OS
- **Overhead**: Calculated virt-launcher overhead
- **Virt-Launcher Req**: Memory requested by the virt-launcher pod
- **Ratio**: Overcommitment ratio as percentage

## Example Output

**Normal mode:**
```
====================================================================================================
MEMORY OVERCOMMITMENT ANALYSIS
====================================================================================================
Guest Memory: 6.0 GiB
Virt-Launcher Overhead: 200.0 MiB
Virt-Launcher Requested Memory: 5.5 GiB
Overcommitment Ratio: 113.0%
Requested Overcommitment Ratio: 200%

Analyzed 2 VMs running in 2 namespaces
```

**Debug mode:**
```
VM Name                        Namespace            Guest Mem    Overhead     Virt-Launcher Req  Ratio
====================================================================================================
my-vm-1                        default               2.0 GiB      168.0 MiB    1.5 GiB            140.0%
my-vm-2                        production            4.0 GiB      168.0 MiB    4.0 GiB            102.0%
====================================================================================================
TOTALS                                              6.0 GiB      336.0 MiB    5.5 GiB            113.0%

Legend:
Ratio = (Guest Memory + Virt-Launcher Overhead) / Virt-Launcher Requested Memory * 100
Ratio = 100% means no overcommitment
Ratio > 100% means memory overcommitment is enabled
```

## How It Works

1. **VM Discovery**: Uses the KubeVirt Custom Resource Definition to find all VirtualMachine objects with status "Running"

2. **Pod Matching**: Efficiently fetches all virt-launcher pods in a single API call and matches them to VMs

3. **Memory Extraction**:
   - Guest memory from VM spec (domain.memory.guest, resources.requests.memory, or instancetype)
   - Virt-launcher requested memory from the 'compute' container in the virt-launcher pod
   - Virt-launcher overhead calculated based on QEMU requirements, CPU count, and device count

4. **Calculation**: Computes the overcommitment ratio as a percentage and identifies statistical outliers

## Troubleshooting

### Common Issues

1. **"KubeVirt CRD not found"**: Ensure KubeVirt is installed in your cluster
2. **"No running VMs found"**: Check that you have VMs in Running state
3. **Connection errors**: Verify your kubeconfig and cluster connectivity

### Debug Mode

For detailed per-VM analysis, use the debug flag:

```bash
python memory_overcommit_analyzer.py --debug
```

## Notes
- Only VMs in "Running" state are analyzed
- The script requires cluster admin or appropriate RBAC permissions to read VM and pod resources
