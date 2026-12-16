from glob import glob
from setuptools import setup

package_name = 'cubepursuit2'

setup(
    name=package_name,
    version='0.1.1',
    packages=[package_name],
    data_files=[
        ('share/ament_index/resource_index/packages', ['resource/' + package_name]),
        ('share/' + package_name, ['package.xml']),
        ('share/' + package_name + '/config', glob('config/*.yaml')),
        ('share/' + package_name + '/launch', glob('launch/*.py')),
    ],
    install_requires=['setuptools'],
    zip_safe=True,
    maintainer='David Cai Liang',
    maintainer_email='dac828@lehigh.edu',
    description='Color-based dice and cone detector that localizes detections in the SLAM map',
    license='MIT',
    entry_points={'console_scripts': [
        'dice_detector = cubepursuit2.dice_detector:main',
    ]},
)
