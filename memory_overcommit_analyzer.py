#!/usr/bin/env python3
"""
OpenShift VM Memory Overcommitment Analyzer

Created by Claude Sonnet 4 (Anthropic AI), prompted by danken@redhat.com

This script connects to an OpenShift cluster using the current kubeconfig
and analyzes memory overcommitment for running VMs by comparing:
- Memory exposed to guest + virt-launcher overhead
- virt-launcher requested memory

Memory overcommitment ratio = (Guest Memory + Virt-Launcher Overhead) / Virt-Launcher Requested Memory
"""

import argparse
import sys
from typing import Dict, List, Optional, Tuple
from dataclasses import dataclass

try:
    from kubernetes import client, config
    from kubernetes.client.rest import ApiException
except ImportError:
    print("Error: kubernetes library not found. Install with: pip install kubernetes")
    sys.exit(1)


@dataclass
class VMMemoryInfo:
    """Container for VM memory information"""
    vm_name: str
    namespace: str
    guest_memory: int  # Memory exposed to guest (bytes)
    virt_launcher_requested: int  # virt-launcher requested memory (bytes)
    virt_launcher_overhead: int  # virt-launcher overhead (bytes)
    overcommit_ratio: float  # Calculated overcommitment ratio (as percentage)


# Global variables for Kubernetes clients
v1_client = None
custom_api_client = None
virt_launcher_pods_cache = {}  # Cache for virt-launcher pods by namespace
instancetype_cache = {}  # Cache for instancetypes


def setup_kubernetes_client():
    """Initialize Kubernetes client using current kubeconfig"""
    global v1_client, custom_api_client
    
    # Try to load kubeconfig from default location
    config.load_kube_config()
    v1_client = client.CoreV1Api()
    custom_api_client = client.CustomObjectsApi()
    print("✓ Connected to OpenShift cluster using current kubeconfig")


def get_running_vms(namespace: Optional[str] = None) -> List[Dict]:
    """Get all running VMs from the cluster or specific namespace"""
    if namespace:
        # List VMs from specific namespace
        vms = custom_api_client.list_namespaced_custom_object(
            group="kubevirt.io",
            version="v1",
            namespace=namespace,
            plural="virtualmachines"
        )
    else:
        # List VMs from all namespaces
        vms = custom_api_client.list_cluster_custom_object(
            group="kubevirt.io",
            version="v1",
            plural="virtualmachines"
        )
    
    running_vms = []
    for vm in vms.get('items', []):
        # Check if VM is running using printableStatus
        status = vm.get('status', {})
        if status.get('printableStatus') == 'Running':
            running_vms.append(vm)
    
    return running_vms


def get_all_virt_launcher_pods() -> Dict[str, Dict[str, Dict]]:
    """Get all virt-launcher pods across all namespaces in one API call"""
    global virt_launcher_pods_cache
    
    # Check if we already have pods cached
    if not virt_launcher_pods_cache:
        # Fetch all virt-launcher pods across all namespaces using label selector
        pods = v1_client.list_pod_for_all_namespaces(
            label_selector="kubevirt.io=virt-launcher"
        )
        
        # Index pods by namespace and VM name for quick lookup
        for pod in pods.items:
            namespace = pod.metadata.namespace
            vm_name = pod.metadata.labels.get('vm.kubevirt.io/name')
            
            if vm_name:
                if namespace not in virt_launcher_pods_cache:
                    virt_launcher_pods_cache[namespace] = {}
                
                # Store the most recent pod for this VM (in case there are multiple)
                if vm_name not in virt_launcher_pods_cache[namespace] or pod.metadata.creation_timestamp > virt_launcher_pods_cache[namespace][vm_name].metadata.creation_timestamp:
                    virt_launcher_pods_cache[namespace][vm_name] = pod
    
    return virt_launcher_pods_cache


def get_all_instancetypes() -> Dict[str, Dict]:
    """Get all instancetypes in one API call"""
    global instancetype_cache
    
    # Check if we already have instancetypes cached
    if not instancetype_cache:
        # Fetch all instancetypes
        instancetypes = custom_api_client.list_cluster_custom_object(
            group="instancetype.kubevirt.io",
            version="v1beta1",
            plural="virtualmachineclusterinstancetypes"
        )
        
        # Index instancetypes by name for quick lookup
        for instancetype in instancetypes.get('items', []):
            name = instancetype['metadata']['name']
            instancetype_cache[name] = instancetype
    
    return instancetype_cache


def get_hco_memory_overcommit_percentage() -> Optional[int]:
    """Get memory overcommit percentage from HCO configuration"""
    try:
        # Get HCO configuration from openshift-cnv namespace
        hco = custom_api_client.get_namespaced_custom_object(
            group="hco.kubevirt.io",
            version="v1beta1",
            namespace="openshift-cnv",
            plural="hyperconvergeds",
            name="kubevirt-hyperconverged"
        )
        
        # Extract memory overcommit percentage from spec.higherWorkloadDensity
        spec = hco.get('spec', {})
        higher_workload_density = spec.get('higherWorkloadDensity', {})
        memory_overcommit_percentage = higher_workload_density.get('memoryOvercommitPercentage')
        
        return memory_overcommit_percentage
        
    except ApiException as e:
        if e.status == 404:
            print(f"Warning: HCO not found in openshift-cnv namespace", file=sys.stderr)
        elif e.status == 403:
            print(f"Warning: Access denied to HCO in openshift-cnv namespace", file=sys.stderr)
        else:
            print(f"Warning: Failed to access HCO (HTTP {e.status}): {e.reason}", file=sys.stderr)
        return None


def get_virt_launcher_pod(vm_name: str, namespace: str, virt_launcher_pods: Dict[str, Dict[str, Dict]]) -> Optional[Dict]:
    """Get the virt-launcher pod for a specific VM from the cached pods"""
    namespace_pods = virt_launcher_pods.get(namespace, {})
    return namespace_pods.get(vm_name)


def parse_memory_string(memory_str: str) -> int:
    """Parse memory string (e.g., '1Gi', '512Mi') to bytes"""
    if not memory_str:
        return 0
    
    memory_str = memory_str.upper()
    
    if memory_str.endswith('GI'):
        return int(float(memory_str[:-2]) * 1024 * 1024 * 1024)
    elif memory_str.endswith('MI'):
        return int(float(memory_str[:-2]) * 1024 * 1024)
    elif memory_str.endswith('KI'):
        return int(float(memory_str[:-2]) * 1024)
    elif memory_str.endswith('G'):
        return int(float(memory_str[:-1]) * 1000 * 1000 * 1000)
    elif memory_str.endswith('M'):
        return int(float(memory_str[:-1]) * 1000 * 1000)
    elif memory_str.endswith('K'):
        return int(float(memory_str[:-1]) * 1000)
    else:
        # Assume bytes
        return int(memory_str)


def get_guest_memory_from_vm_spec(vm: Dict) -> int:
    """Extract guest memory from VM spec, checking multiple possible locations"""
    spec = vm.get('spec', {})
    template_spec = spec.get('template', {}).get('spec', {})
    domain = template_spec.get('domain', {})
    
    # First, check if guest memory is explicitly set
    memory = domain.get('memory', {})
    if memory and 'guest' in memory:
        return parse_memory_string(memory['guest'])
    
    # Check resources.requests.memory
    resources = domain.get('resources', {})
    requests = resources.get('requests', {})
    if requests and 'memory' in requests:
        return parse_memory_string(requests['memory'])
    
    # Check resources.limits.memory
    limits = resources.get('limits', {})
    if limits and 'memory' in limits:
        return parse_memory_string(limits['memory'])
    
    # If no memory found in VM spec, check if it's defined in instancetype
    instancetype_name = spec.get('instancetype', {}).get('name')
    if instancetype_name:
        # Get all instancetypes (cached after first call)
        all_instancetypes = get_all_instancetypes()
        instancetype = all_instancetypes.get(instancetype_name)
        if instancetype:
            instancetype_spec = instancetype.get('spec', {})
            instancetype_memory = instancetype_spec.get('memory', {})
            if instancetype_memory and 'guest' in instancetype_memory:
                return parse_memory_string(instancetype_memory['guest'])
    
    return 0


def calculate_virt_launcher_overhead(vm: Dict) -> int:
    """Calculate virt-launcher overhead based on VM spec"""
    spec = vm.get('spec', {})
    template_spec = spec.get('template', {}).get('spec', {})
    domain = template_spec.get('domain', {})
    
    # Get guest memory
    guest_memory = get_guest_memory_from_vm_spec(vm)
    
    # CPU configuration
    cpu_spec = domain.get('cpu', {})
    cores = cpu_spec.get('cores', 1)
    sockets = cpu_spec.get('sockets', 1)
    threads = cpu_spec.get('threads', 1)
    vcpus = cores * sockets * threads
    
    # Device configuration
    devices = domain.get('devices', {})
    disks = devices.get('disks', [])
    interfaces = devices.get('interfaces', [])
    
    # Virt-launcher memory request typically includes:
    # 1. Guest memory (the VM's allocated memory)
    # 2. QEMU overhead (varies by configuration)
    # 3. Additional virtualization stack overhead
    
    # Base QEMU overhead (varies by guest memory size)
    if guest_memory < 1024 * 1024 * 1024:  # < 1GB
        qemu_overhead = 64 * 1024 * 1024  # 64MB
    elif guest_memory < 4 * 1024 * 1024 * 1024:  # < 4GB
        qemu_overhead = 128 * 1024 * 1024  # 128MB
    else:  # >= 4GB
        qemu_overhead = 256 * 1024 * 1024  # 256MB
    
    # CPU overhead (additional memory per vCPU)
    cpu_overhead = vcpus * 16 * 1024 * 1024  # 16MB per vCPU
    
    # Device overhead (memory for device emulation)
    device_overhead = (len(disks) + len(interfaces)) * 32 * 1024 * 1024  # 32MB per device
    
    # Additional virtualization stack overhead
    stack_overhead = 64 * 1024 * 1024  # 64MB for libvirt, etc.
    
    # Total overhead (excluding guest memory)
    total_overhead = qemu_overhead + cpu_overhead + device_overhead + stack_overhead
    
    return int(total_overhead)


def extract_memory_info(vm: Dict, virt_launcher_pods: Dict[str, Dict[str, Dict]]) -> Optional[VMMemoryInfo]:
    """Extract memory information for a VM"""
    vm_name = vm['metadata']['name']
    namespace = vm['metadata']['namespace']
    
    # Get guest memory from VM spec
    guest_memory = get_guest_memory_from_vm_spec(vm)
    
    # Get virt-launcher pod
    virt_launcher_pod = get_virt_launcher_pod(vm_name, namespace, virt_launcher_pods)
    if not virt_launcher_pod:
        return None
    
    # Get virt-launcher requested memory from the 'compute' container
    containers = virt_launcher_pod.spec.containers
    if not containers:
        return None
    
    # Find the 'compute' container (the actual virt-launcher)
    virt_launcher_container = None
    for container in containers:
        if container.name == 'compute':
            virt_launcher_container = container
            break
    
    if not virt_launcher_container:
        return None
    
    resources = virt_launcher_container.resources
    if not resources or not resources.requests or 'memory' not in resources.requests:
        return None
    
    virt_launcher_requested = parse_memory_string(resources.requests['memory'])
    
    # Calculate virt-launcher overhead
    virt_launcher_overhead = calculate_virt_launcher_overhead(vm)
    
    # Calculate overcommitment ratio as percentage
    total_memory = guest_memory + virt_launcher_overhead
    overcommit_ratio = (total_memory / virt_launcher_requested * 100) if virt_launcher_requested > 0 else 0.0
    
    return VMMemoryInfo(
        vm_name=vm_name,
        namespace=namespace,
        guest_memory=guest_memory,
        virt_launcher_requested=virt_launcher_requested,
        virt_launcher_overhead=virt_launcher_overhead,
        overcommit_ratio=overcommit_ratio
    )


def format_bytes(bytes_value: int) -> str:
    """Format bytes in human-readable format"""
    for unit in ['B', 'KiB', 'MiB', 'GiB', 'TiB']:
        if bytes_value < 1024.0:
            return f"{bytes_value:.1f} {unit}"
        bytes_value /= 1024.0
    return f"{bytes_value:.1f} PiB"


def detect_outliers(memory_info_list: List[VMMemoryInfo]) -> List[VMMemoryInfo]:
    """Detect VMs with outlier overcommitment ratios"""
    if len(memory_info_list) < 3:
        return []
    
    # Calculate mean and standard deviation
    ratios = [info.overcommit_ratio for info in memory_info_list if info.overcommit_ratio > 0]
    if len(ratios) < 3:
        return []
    
    mean_ratio = sum(ratios) / len(ratios)
    variance = sum((ratio - mean_ratio) ** 2 for ratio in ratios) / len(ratios)
    std_dev = variance ** 0.5
    
    # Find outliers (more than 2 standard deviations from mean)
    outliers = []
    for info in memory_info_list:
        if info.overcommit_ratio > 0 and abs(info.overcommit_ratio - mean_ratio) > 2 * std_dev:
            outliers.append(info)
    
    return outliers


def analyze_memory_overcommitment(namespace: Optional[str] = None, debug: bool = False) -> List[VMMemoryInfo]:
    """Analyze memory overcommitment for running VMs"""
    if debug:
        if namespace:
            print(f"Analyzing VMs in namespace: {namespace}")
        else:
            print("Analyzing VMs across all namespaces")
    
    # Get all running VMs
    running_vms = get_running_vms(namespace)
    print(f"Found {len(running_vms)} running VMs")
    
    if not running_vms:
        return []
    
    # Get all virt-launcher pods in one API call
    virt_launcher_pods = get_all_virt_launcher_pods()
    
    # Extract memory information for each VM
    memory_info_list = []
    for vm in running_vms:
        memory_info = extract_memory_info(vm, virt_launcher_pods)
        if memory_info:
            memory_info_list.append(memory_info)
    
    return memory_info_list


def print_table_results(memory_info_list: List[VMMemoryInfo]):
    """Print results in table format"""
    if not memory_info_list:
        print("No memory information available")
        return
    
    # Print header
    print(f"{'VM Name':<30} {'Namespace':<20} {'Guest Mem':<12} {'Overhead':<12} {'Virt-Launcher Req':<18} {'Ratio':<8}")
    print("=" * 100)
    
    # Print per-VM rows
    for info in memory_info_list:
        print(f"{info.vm_name:<30} {info.namespace:<20} {format_bytes(info.guest_memory):<12} {format_bytes(info.virt_launcher_overhead):<12} {format_bytes(info.virt_launcher_requested):<18} {info.overcommit_ratio:.1f}%")
    
    # Calculate and print totals
    total_guest_memory = sum(info.guest_memory for info in memory_info_list)
    total_overhead = sum(info.virt_launcher_overhead for info in memory_info_list)
    total_virt_launcher_requested = sum(info.virt_launcher_requested for info in memory_info_list)
    total_ratio = ((total_guest_memory + total_overhead) / total_virt_launcher_requested * 100) if total_virt_launcher_requested > 0 else 0.0
    
    print("=" * 100)
    print(f"{'TOTALS':<30} {'':<20} {format_bytes(total_guest_memory):<12} {format_bytes(total_overhead):<12} {format_bytes(total_virt_launcher_requested):<18} {total_ratio:.1f}%")
    
    print()
    print("Legend:")
    print("Ratio = (Guest Memory + Virt-Launcher Overhead) / Virt-Launcher Requested Memory * 100")
    print("Ratio = 100% means no overcommitment")
    print("Ratio > 100% means memory overcommitment is enabled")




def print_clean_results(memory_info_list: List[VMMemoryInfo]):
    """Print results in clean, line-by-line format"""
    if not memory_info_list:
        print("No memory information available")
        return
    
    # Calculate totals
    total_guest_memory = sum(info.guest_memory for info in memory_info_list)
    total_overhead = sum(info.virt_launcher_overhead for info in memory_info_list)
    total_virt_launcher_requested = sum(info.virt_launcher_requested for info in memory_info_list)
    total_ratio = ((total_guest_memory + total_overhead) / total_virt_launcher_requested * 100) if total_virt_launcher_requested > 0 else 0.0
    
    # Get unique namespaces count
    unique_namespaces = len(set(info.namespace for info in memory_info_list))
    
    print("=" * 100)
    print("MEMORY OVERCOMMITMENT ANALYSIS")
    print("=" * 100)
    print(f"Guest Memory: {format_bytes(total_guest_memory)}")
    print(f"Virt-Launcher Overhead: {format_bytes(total_overhead)}")
    print(f"Virt-Launcher Requested Memory: {format_bytes(total_virt_launcher_requested)}")
    print(f"Overcommitment Ratio: {total_ratio:.1f}%")
    
    hco_memory_overcommit = get_hco_memory_overcommit_percentage()
    if hco_memory_overcommit is not None:
        print(f"Requested Overcommitment Ratio: {hco_memory_overcommit}%")
    else:
        print("Requested Overcommitment Ratio: Not configured or accessible")
    
    print()
    print(f"Analyzed {len(memory_info_list)} VMs running in {unique_namespaces} namespaces")
    
    print()
    
    # Show outliers if any
    outliers = detect_outliers(memory_info_list)
    if outliers:
        print("VMs with unusual overcommitment ratios:")
        # Sort outliers by guest memory size (largest first)
        sorted_outliers = sorted(outliers, key=lambda x: x.guest_memory, reverse=True)
        for outlier in sorted_outliers:
            guest_mem = format_bytes(outlier.guest_memory)
            overhead = format_bytes(outlier.virt_launcher_overhead)
            requested = format_bytes(outlier.virt_launcher_requested)
            print(f"  {outlier.namespace}/{outlier.vm_name}: ({guest_mem}+{overhead})/{requested}={outlier.overcommit_ratio:.1f}%")
        print()




def main():
    """Main function"""
    parser = argparse.ArgumentParser(description='Analyze VM memory overcommitment in OpenShift')
    parser.add_argument(
        '--namespace', '-n',
        type=str,
        help='Namespace to analyze (default: all namespaces)'
    )
    parser.add_argument(
        '--debug', '-d',
        action='store_true',
        help='Show detailed per-VM analysis and verbose output'
    )
    
    args = parser.parse_args()
    setup_kubernetes_client()
    memory_info_list = analyze_memory_overcommitment(args.namespace, args.debug)
    
    # Print results
    if not memory_info_list:
        print("No running VMs found")
        return
    
    if args.debug:
        # Debug mode: show detailed table first, then clean summary
        print_table_results(memory_info_list)
        print("\n")
        print_clean_results(memory_info_list)
    else:
        # Normal mode: show clean summary
        print_clean_results(memory_info_list)


if __name__ == '__main__':
    main()