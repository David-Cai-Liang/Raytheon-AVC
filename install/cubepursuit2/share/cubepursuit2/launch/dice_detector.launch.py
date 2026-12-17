import os

from ament_index_python.packages import get_package_share_directory
from launch import LaunchDescription
from launch.actions import DeclareLaunchArgument
from launch.conditions import IfCondition
from launch.substitutions import LaunchConfiguration
from launch_ros.actions import Node
from launch_ros.parameter_descriptions import ParameterValue


def generate_launch_description():
    config = os.path.join(get_package_share_directory('cubepursuit2'),
                          'config', 'dice_detector.yaml')

    return LaunchDescription([
        DeclareLaunchArgument('target_color', default_value='none'),
        DeclareLaunchArgument('use_sim_time', default_value='false'),
        # RealSense defaults (Humble). Verify with `ros2 topic list` once the camera is up.
        DeclareLaunchArgument('image_topic', default_value='/camera/camera/color/image_raw'),
        DeclareLaunchArgument('info_topic', default_value='/camera/camera/color/camera_info'),
        # Set false if your robot already publishes base_link -> camera_link.
        DeclareLaunchArgument('publish_camera_tf', default_value='true'),

        # PLACEHOLDER mounting offsets (metres / radians). Measure these on the car.
        Node(
            package='tf2_ros', executable='static_transform_publisher',
            condition=IfCondition(LaunchConfiguration('publish_camera_tf')),
            arguments=['--x', '0.335', '--y', '0.0', '--z', '0.085',
                       '--yaw', '0.0', '--pitch', '0.0', '--roll', '0.0',
                       '--frame-id', 'base_link', '--child-frame-id', 'camera_link'],
        ),

        Node(
            package='cubepursuit2', executable='dice_detector',
            name='dice_detector', output='screen',
            parameters=[config, {
                'use_sim_time': ParameterValue(LaunchConfiguration('use_sim_time'), value_type=bool),
                'target_color': ParameterValue(LaunchConfiguration('target_color'), value_type=str),
            }],
            remappings=[
                ('/camera/image_raw', LaunchConfiguration('image_topic')),
                ('/camera/camera_info', LaunchConfiguration('info_topic')),
            ],
        ),
    ])
