import os
from ament_index_python.packages import get_package_share_directory
from launch import LaunchDescription
from launch_ros.actions import Node


def generate_launch_description():
    cfg = os.path.join(get_package_share_directory('cube_pursuit'), 'config', 'cube_pursuit.yaml')
    return LaunchDescription([
        Node(package='cube_pursuit', executable='cube_pursuit_node',
             name='cube_pursuit', output='screen', parameters=[cfg]),
    ])
