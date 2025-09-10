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
import json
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
    overcommit_ratio: float  # Calculated overcommitment ratio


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
    
    # Check if we already have all pods cached
    if 'all_pods' not in virt_launcher_pods_cache:
        # Fetch all virt-launcher pods across all namespaces using label selector
        pods = v1_client.list_pod_for_all_namespaces(
            label_selector="kubevirt.io=virt-launcher"
        )
        
        # Index pods by namespace and VM name for quick lookup
        all_pods_by_namespace = {}
        for pod in pods.items:
            namespace = pod.metadata.namespace
            vm_name = pod.metadata.labels.get('vm.kubevirt.io/name')
            
            if vm_name:
                if namespace not in all_pods_by_namespace:
                    all_pods_by_namespace[namespace] = {}
                
                # Store the most recent pod for this VM (in case there are multiple)
                if vm_name not in all_pods_by_namespace[namespace] or pod.metadata.creation_timestamp > all_pods_by_namespace[namespace][vm_name].metadata.creation_timestamp:
                    all_pods_by_namespace[namespace][vm_name] = pod
        
        virt_launcher_pods_cache['all_pods'] = all_pods_by_namespace
    
    return virt_launcher_pods_cache['all_pods']


def get_all_instancetypes() -> Dict[str, Dict]:
    """Get all instancetypes in one API call"""
    global instancetype_cache
    
    # Check if we already have all instancetypes cached
    if 'all_instancetypes' not in instancetype_cache:
        # Fetch all instancetypes
        instancetypes = custom_api_client.list_cluster_custom_object(
            group="instancetype.kubevirt.io",
            version="v1beta1",
            plural="virtualmachineclusterinstancetypes"
        )
        
        # Index instancetypes by name for quick lookup
        instancetypes_by_name = {}
        for instancetype in instancetypes.get('items', []):
            name = instancetype['metadata']['name']
            instancetypes_by_name[name] = instancetype
        
        instancetype_cache['all_instancetypes'] = instancetypes_by_name
    
    return instancetype_cache['all_instancetypes']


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
        
    except Exception:
        # If HCO is not found or accessible, return None
        return None


def get_virt_launcher_pod(vm_name: str, namespace: str, virt_launcher_pods: Dict[str, Dict[str, Dict]]) -> Optional[Dict]:
    """Get the virt-launcher pod for a specific VM from the cached pods"""
    namespace_pods = virt_launcher_pods.get(namespace, {})
    return namespace_pods.get(vm_name)


def parse_memory_string(memory_str: str) -> int:
    """Parse memory string (e.g., '1Gi', '512Mi') to bytes"""
    if not memory_str or memory_str == '0':
        return 0
    
    memory_str = memory_str.upper()
    
    # Handle different units
    if memory_str.endswith('GI'):
        return int(float(memory_str[:-2]) * 1024 * 1024 * 1024)
    elif memory_str.endswith('G'):
        return int(float(memory_str[:-1]) * 1000 * 1000 * 1000)
    elif memory_str.endswith('MI'):
        return int(float(memory_str[:-2]) * 1024 * 1024)
    elif memory_str.endswith('M'):
        return int(float(memory_str[:-1]) * 1000 * 1000)
    elif memory_str.endswith('KI'):
        return int(float(memory_str[:-2]) * 1024)
    elif memory_str.endswith('K'):
        return int(float(memory_str[:-1]) * 1000)
    else:
        # Assume bytes
        return int(memory_str)


def get_guest_memory_from_vm_spec(vm: Dict) -> int:
    """Extract guest memory from VM spec, checking multiple possible locations"""
    spec = vm.get('spec', {})
    template = spec.get('template', {})
    domain = template.get('spec', {}).get('domain', {})
    
    # First, check for explicit guest memory in domain.memory.guest
    memory = domain.get('memory', {})
    if memory and 'guest' in memory:
        return parse_memory_string(memory['guest'])
    
    # Second, check for memory in resources.requests.memory
    resources = domain.get('resources', {})
    requests = resources.get('requests', {})
    if 'memory' in requests:
        return parse_memory_string(requests['memory'])
    
    # Third, check for memory in resources.limits.memory
    limits = resources.get('limits', {})
    if 'memory' in limits:
        return parse_memory_string(limits['memory'])
    
    # If no memory found in VM spec, check if it's defined in instancetype
    instancetype_name = spec.get('instancetype', {}).get('name')
    if instancetype_name:
        try:
            # Get all instancetypes (cached after first call)
            all_instancetypes = get_all_instancetypes()
            instancetype = all_instancetypes.get(instancetype_name)
            if instancetype:
                instancetype_spec = instancetype.get('spec', {})
                instancetype_memory = instancetype_spec.get('memory', {})
                if instancetype_memory and 'guest' in instancetype_memory:
                    return parse_memory_string(instancetype_memory['guest'])
        except:
            # If we can't get the instancetype, continue with 0
            pass
    
    return 0


def calculate_virt_launcher_overhead(vm: Dict) -> int:
    """Calculate virt-launcher overhead based on VM spec"""
    # Base overhead for virt-launcher (libvirt, qemu, etc.)
    base_overhead = 100 * 1024 * 1024  # 100MB base overhead
    
    # Additional overhead based on VM configuration
    spec = vm.get('spec', {})
    template = spec.get('template', {})
    domain = template.get('spec', {}).get('domain', {})
    
    # CPU overhead (roughly 8MB per vCPU)
    cpu = domain.get('cpu', {})
    cores = cpu.get('cores', 1)
    sockets = cpu.get('sockets', 1)
    threads = cpu.get('threads', 1)
    total_vcpus = cores * sockets * threads
    cpu_overhead = total_vcpus * 8 * 1024 * 1024  # 8MB per vCPU
    
    # Memory overhead (roughly 1% of guest memory, minimum 50MB)
    guest_memory = get_guest_memory_from_vm_spec(vm)
    memory_overhead = max(guest_memory * 0.01, 50 * 1024 * 1024)  # 1% or 50MB minimum
    
    # Device overhead (roughly 10MB per device)
    devices = domain.get('devices', {})
    disk_count = len(devices.get('disks', []))
    interface_count = len(devices.get('interfaces', []))
    device_count = disk_count + interface_count
    device_overhead = device_count * 10 * 1024 * 1024  # 10MB per device
    
    total_overhead = base_overhead + cpu_overhead + memory_overhead + device_overhead
    return int(total_overhead)


def extract_memory_info(vm: Dict, virt_launcher_pod: Optional[Dict]) -> Optional[VMMemoryInfo]:
    """Extract memory information from VM and virt-launcher pod"""
    vm_name = vm['metadata']['name']
    namespace = vm['metadata']['namespace']
    
    # Get guest memory using the improved function
    guest_memory = get_guest_memory_from_vm_spec(vm)
    
    # Get virt-launcher requested memory
    virt_launcher_requested = 0
    virt_launcher_overhead = 0
    
    if virt_launcher_pod:
        # Get requested memory from virt-launcher pod
        containers = virt_launcher_pod.spec.containers
        for container in containers:
            if container.name == 'compute':
                requests = container.resources.requests or {}
                memory_request = requests.get('memory', '0')
                virt_launcher_requested = parse_memory_string(memory_request)
                break
        
        # Calculate overhead based on VM spec
        virt_launcher_overhead = calculate_virt_launcher_overhead(vm)
    
    # Calculate overcommitment ratio
    total_exposed = guest_memory + virt_launcher_overhead
    if virt_launcher_requested > 0:
        overcommit_ratio = total_exposed / virt_launcher_requested
    else:
        overcommit_ratio = 0.0
    
    return VMMemoryInfo(
        vm_name=vm_name,
        namespace=namespace,
        guest_memory=guest_memory,
        virt_launcher_requested=virt_launcher_requested,
        virt_launcher_overhead=virt_launcher_overhead,
        overcommit_ratio=overcommit_ratio
    )


def format_bytes(bytes_value: int) -> str:
    """Format bytes to human readable string"""
    for unit in ['B', 'KiB', 'MiB', 'GiB', 'TiB']:
        if bytes_value < 1024.0:
            return f"{bytes_value:.1f} {unit}"
        bytes_value /= 1024.0
    return f"{bytes_value:.1f} PiB"


def analyze_memory_overcommitment(namespace: Optional[str] = None, debug: bool = False) -> List[VMMemoryInfo]:
    """Main analysis function"""
    if debug:
        print("Starting memory overcommitment analysis...")
    
    # Get all running VMs
    running_vms = get_running_vms(namespace)
    if not running_vms:
        if namespace:
            print(f"No running VMs found in namespace: {namespace}")
        else:
            print("No running VMs found")
        return []
    
    if debug:
        print(f"Found {len(running_vms)} running VMs")
    
    if debug:
        print("Fetching all virt-launcher pods across all namespaces...")
    
    # Fetch all virt-launcher pods efficiently (one API call for all namespaces)
    virt_launcher_pods = get_all_virt_launcher_pods()
    
    # Count total virt-launcher pods found
    total_pods = sum(len(pods) for pods in virt_launcher_pods.values())
    if debug:
        print(f"Found {total_pods} virt-launcher pods across {len(virt_launcher_pods)} namespaces")
    
    memory_info_list = []
    
    for vm in running_vms:
        vm_name = vm['metadata']['name']
        vm_namespace = vm['metadata']['namespace']
        
        if debug:
            print(f"Analyzing VM: {vm_name} in namespace: {vm_namespace}")
        
        # Get virt-launcher pod from cache
        virt_launcher_pod = get_virt_launcher_pod(vm_name, vm_namespace, virt_launcher_pods)
        if not virt_launcher_pod and debug:
            print(f"  Warning: No virt-launcher pod found for VM {vm_name} (VM and pod may not be synchronized)")
        
        # Extract memory information
        memory_info = extract_memory_info(vm, virt_launcher_pod)
        if memory_info:
            memory_info_list.append(memory_info)
    
    return memory_info_list


def print_table_results(memory_info_list: List[VMMemoryInfo], debug: bool = False):
    """Print results in table format"""
    print("\n" + "="*100)
    print("MEMORY OVERCOMMITMENT ANALYSIS")
    print("="*100)
    
    if debug:
        print(f"{'VM Name':<30} {'Namespace':<20} {'Guest Mem':<12} {'Overhead':<12} {'Virt-Launcher Req':<18} {'Ratio':<8}")
        print("-"*100)
    
    total_guest_memory = 0
    total_virt_launcher_requested = 0
    total_overhead = 0
    
    for info in memory_info_list:
        if debug:
            print(f"{info.vm_name:<30} {info.namespace:<20} "
                  f"{format_bytes(info.guest_memory):<12} "
                  f"{format_bytes(info.virt_launcher_overhead):<12} "
                  f"{format_bytes(info.virt_launcher_requested):<18} "
                  f"{info.overcommit_ratio:.2f}x")
        
        total_guest_memory += info.guest_memory
        total_virt_launcher_requested += info.virt_launcher_requested
        total_overhead += info.virt_launcher_overhead
    
    if debug:
        print("-"*100)
    
    # Calculate total overcommitment ratio
    total_exposed = total_guest_memory + total_overhead
    total_ratio = total_exposed / total_virt_launcher_requested if total_virt_launcher_requested > 0 else 0
    
    print(f"{'TOTALS':<30} {'':<20} "
          f"{format_bytes(total_guest_memory):<12} "
          f"{format_bytes(total_overhead):<12} "
          f"{format_bytes(total_virt_launcher_requested):<18} "
          f"{total_ratio:.2f}x")
    
    print("\nLegend:")
    print("  Ratio = (Guest Memory + Virt-Launcher Overhead) / Virt-Launcher Requested Memory")
    print("  Ratio = 1.0x means no overcommitment (100%)")
    print("  Ratio > 1.0x means memory overcommitment is enabled")


def print_json_results(memory_info_list: List[VMMemoryInfo]):
    """Print results in JSON format"""
    results = []
    for info in memory_info_list:
        results.append({
            'vm_name': info.vm_name,
            'namespace': info.namespace,
            'guest_memory_bytes': info.guest_memory,
            'guest_memory_human': format_bytes(info.guest_memory),
            'virt_launcher_requested_bytes': info.virt_launcher_requested,
            'virt_launcher_requested_human': format_bytes(info.virt_launcher_requested),
            'virt_launcher_overhead_bytes': info.virt_launcher_overhead,
            'virt_launcher_overhead_human': format_bytes(info.virt_launcher_overhead),
            'total_exposed_bytes': info.guest_memory + info.virt_launcher_overhead,
            'total_exposed_human': format_bytes(info.guest_memory + info.virt_launcher_overhead),
            'overcommit_ratio': info.overcommit_ratio
        })
    
    print(json.dumps(results, indent=2))


def detect_outliers(memory_info_list: List[VMMemoryInfo]) -> List[VMMemoryInfo]:
    """Detect VMs with outlier overcommitment ratios"""
    if len(memory_info_list) < 3:
        # Need at least 3 VMs to detect outliers
        return []
    
    # Calculate statistics
    ratios = [info.overcommit_ratio for info in memory_info_list if info.overcommit_ratio > 0]
    if len(ratios) < 3:
        return []
    
    import statistics
    
    mean_ratio = statistics.mean(ratios)
    stdev_ratio = statistics.stdev(ratios)
    
    # Define outliers as VMs with ratios more than 2 standard deviations from the mean
    outlier_threshold = 2.0
    outliers = []
    
    for info in memory_info_list:
        if info.overcommit_ratio > 0:
            z_score = abs(info.overcommit_ratio - mean_ratio) / stdev_ratio if stdev_ratio > 0 else 0
            if z_score > outlier_threshold:
                outliers.append(info)
    
    return outliers


def print_clean_results(memory_info_list: List[VMMemoryInfo]):
    """Print results in clean, line-by-line format"""
    if not memory_info_list:
        print("No memory information to display")
        return
    
    # Calculate totals
    total_guest_memory = sum(info.guest_memory for info in memory_info_list)
    total_virt_launcher_requested = sum(info.virt_launcher_requested for info in memory_info_list)
    total_overhead = sum(info.virt_launcher_overhead for info in memory_info_list)
    
    # Calculate total overcommitment ratio
    total_exposed = total_guest_memory + total_overhead
    total_ratio = total_exposed / total_virt_launcher_requested if total_virt_launcher_requested > 0 else 0
    
    # Count unique namespaces
    unique_namespaces = len(set(info.namespace for info in memory_info_list))
    
    print("MEMORY OVERCOMMITMENT ANALYSIS")
    print("=" * 50)
    print(f"Analyzed {len(memory_info_list)} VMs running in {unique_namespaces} namespaces")
    
    hco_memory_overcommit = get_hco_memory_overcommit_percentage()
    if hco_memory_overcommit is not None:
        print(f"Cluster Memory Overcommit Setting: {hco_memory_overcommit}%")
    else:
        print("Cluster Memory Overcommit Setting: Not configured or accessible")
    
    print()
    print(f"Guest Memory: {format_bytes(total_guest_memory)}")
    print(f"Virt-Launcher Overhead: {format_bytes(total_overhead)}")
    print(f"Virt-Launcher Requested Memory: {format_bytes(total_virt_launcher_requested)}")
    print(f"Overcommitment Ratio: {total_ratio:.2f}x")
    
    # Detect and show outliers
    outliers = detect_outliers(memory_info_list)
    if outliers:
        print()
        print("OUTLIERS (VMs with unusual overcommitment ratios):")
        for outlier in sorted(outliers, key=lambda x: abs(x.overcommit_ratio - total_ratio), reverse=True):
            print(f"  {outlier.vm_name} ({outlier.namespace}): {outlier.overcommit_ratio:.2f}x ratio")
    
    print()
    print("Legend:")
    print("  Ratio = (Guest Memory + Virt-Launcher Overhead) / Virt-Launcher Requested Memory")
    print("  Ratio = 1.0x means no overcommitment (100%)")
    print("  Ratio > 1.0x means memory overcommitment is enabled")


def print_results(memory_info_list: List[VMMemoryInfo], output_format: str = 'table', debug: bool = False):
    """Print analysis results"""
    if not memory_info_list:
        print("No memory information to display")
        return
    
    if output_format == 'json':
        print_json_results(memory_info_list)
    elif debug:
        print_table_results(memory_info_list, debug)
    else:
        print_clean_results(memory_info_list)


def main():
    parser = argparse.ArgumentParser(
        description="Analyze memory overcommitment in OpenShift VMs",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  python memory_overcommit_analyzer.py                    # Analyze VMs from all namespaces (totals only)
  python memory_overcommit_analyzer.py --debug            # Show detailed per-VM analysis
  python memory_overcommit_analyzer.py --format json      # Output in JSON format
  python memory_overcommit_analyzer.py --namespace my-ns  # Analyze VMs from specific namespace
        """
    )
    
    parser.add_argument(
        '--format', '-f',
        choices=['table', 'json'],
        default='table',
        help='Output format (default: table)'
    )
    
    parser.add_argument(
        '--namespace', '-n',
        help='Analyze VMs from specific namespace only (default: all namespaces)'
    )
    
    parser.add_argument(
        '--debug',
        action='store_true',
        help='Show detailed per-VM analysis and verbose output'
    )

    args = parser.parse_args()
    setup_kubernetes_client()
    memory_info_list = analyze_memory_overcommitment(args.namespace, args.debug)
    print_results(memory_info_list, args.format, args.debug)


if __name__ == "__main__":
    main()
