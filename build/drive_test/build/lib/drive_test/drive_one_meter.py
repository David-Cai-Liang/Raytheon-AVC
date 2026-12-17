#!/usr/bin/env python3
import math
import rclpy
from rclpy.node import Node
from nav_msgs.msg import Odometry
from ackermann_msgs.msg import AckermannDriveStamped


class DriveOneMeter(Node):
    def __init__(self):
        super().__init__('drive_one_meter')

        self.declare_parameter('odom_topic', '/odom')
        self.declare_parameter('drive_topic', '/drive0')
        self.declare_parameter('speed', 0.5)           # m/s
        self.declare_parameter('steering_angle', 0.2)  # rad, positive = left
        self.declare_parameter('distance', 1.0)        # m

        self.speed = self.get_parameter('speed').value
        self.steer = self.get_parameter('steering_angle').value
        self.target = self.get_parameter('distance').value

        self.start = None
        self.dist = 0.0
        self.last = None
        self.path = 0.0
        self.done = False

        self.pub = self.create_publisher(
            AckermannDriveStamped, self.get_parameter('drive_topic').value, 10)
        self.create_subscription(
            Odometry, self.get_parameter('odom_topic').value, self.odom_cb, 10)

        # Publish at 30 Hz so the mux never times out
        self.create_timer(1.0 / 30.0, self.timer_cb)

    def send(self, speed, steer):
        msg = AckermannDriveStamped()
        msg.header.stamp = self.get_clock().now().to_msg()
        msg.header.frame_id = 'base_link'
        msg.drive.speed = float(speed)
        msg.drive.steering_angle = float(steer)
        self.pub.publish(msg)

    def odom_cb(self, msg):
        x = msg.pose.pose.position.x
        y = msg.pose.pose.position.y
        if self.start is None:
            self.start = (x, y)
        if self.last is not None:
            self.path += math.hypot(x - self.last[0], y - self.last[1])
        self.last = (x, y)
        self.dist = self.path

    def timer_cb(self):
        if self.start is None:
            self.send(0.0, 0.0)
            self.get_logger().warn('Waiting for /odom...', throttle_duration_sec=2.0)
            return
        if self.done:
            self.send(0.0, 0.0)
            return
        if self.dist < self.target:
            self.send(self.speed, self.steer)
        else:
            self.done = True
            self.send(0.0, 0.0)
            self.get_logger().info(f'Reached {self.dist:.2f} m, stopped.')


def main():
    rclpy.init()
    node = DriveOneMeter()
    try:
        rclpy.spin(node)
    except KeyboardInterrupt:
        pass
    finally:
        if rclpy.ok():
	        node.send(0.0, 0.0)
        node.destroy_node()
        if rclpy.ok():
            rclpy.shutdown()


if __name__ == '__main__':
    main()
