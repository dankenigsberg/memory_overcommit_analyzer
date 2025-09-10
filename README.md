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

### Output Formats

**Table format (default):**
```bash
python memory_overcommit_analyzer.py --format table
```

**JSON format:**
```bash
python memory_overcommit_analyzer.py --format json
```

### Filter by Namespace
```bash
python memory_overcommit_analyzer.py --namespace my-vm-namespace
```

## Output Explanation

### Table Format
The script displays a table with the following columns:

- **VM Name**: Name of the virtual machine
- **Namespace**: Kubernetes namespace containing the VM
- **Guest Mem**: Memory allocated to the guest OS
- **Virt-Launcher Req**: Memory requested by the virt-launcher pod
- **Overhead**: Estimated virt-launcher overhead (typically 100MB)
- **Total Exposed**: Guest memory + virt-launcher overhead
- **Ratio**: Overcommitment ratio

### JSON Format
Returns structured JSON data with both human-readable and byte values for all memory metrics.

## Example Output

```
========================================================================================================================
MEMORY OVERCOMMITMENT ANALYSIS
========================================================================================================================
VM Name                         Namespace             Guest Mem   Virt-Launcher Req   Overhead     Total Exposed    Ratio   
------------------------------------------------------------------------------------------------------------------------
my-vm-1                        default               2.0 GiB     1.5 GiB             100.0 MiB    2.1 GiB          1.40x   
my-vm-2                        production            4.0 GiB     4.0 GiB             100.0 MiB    4.1 GiB          1.02x   
------------------------------------------------------------------------------------------------------------------------
TOTALS                                         6.0 GiB     5.5 GiB                     6.2 GiB          1.13x   

Legend:
  Ratio = (Guest Memory + Virt-Launcher Overhead) / Virt-Launcher Requested Memory
  Ratio = 1.0x means no overcommitment (100%)
  Ratio > 1.0x means memory overcommitment is enabled
```

## How It Works

1. **VM Discovery**: Uses the KubeVirt Custom Resource Definition to find all VirtualMachine objects with status "Running"

2. **Pod Matching**: For each VM, finds the corresponding virt-launcher pod by matching VM name patterns

3. **Memory Extraction**:
   - Guest memory from VM spec resources.requests.memory
   - Virt-launcher requested memory from pod spec containers[compute].resources.requests.memory
   - Virt-launcher overhead estimated at 100MB (typical value)

4. **Calculation**: Computes the overcommitment ratio and formats results

## Troubleshooting

### Common Issues

1. **"KubeVirt CRD not found"**: Ensure KubeVirt is installed in your cluster
2. **"No running VMs found"**: Check that you have VMs in Running state
3. **Connection errors**: Verify your kubeconfig and cluster connectivity

### Debug Mode

For more detailed output, you can modify the script to add debug logging or run with verbose Python:

```bash
python -v memory_overcommit_analyzer.py
```

## Notes
- Only VMs in "Running" state are analyzed
- The script requires cluster admin or appropriate RBAC permissions to read VM and pod resources
