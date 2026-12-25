#!/bin/bash

set -e

start_redis_port() {
	local port="$1"
	if redis-cli -p "$port" ping >/dev/null 2>&1; then
		return
	fi

	redis-server --daemonize yes --port "$port" --save "" --appendonly no --dir /tmp
	for _ in {1..20}; do
		if redis-cli -p "$port" ping >/dev/null 2>&1; then
			return
		fi
		sleep 1
	done

	echo "Redis did not start on port $port"
	exit 1
}

# The tests run on the approved commits and not on whatever the version-16 branches hold on the day.
# Each app is fetched at its commit first and installed from that copy, so newer code is never installed, not even in between.
approved_copy() {
	local app="$1" commit="$2" branch="$3"
	git init --quiet ~/approved/"$app"
	git -C ~/approved/"$app" fetch --depth 1 "https://github.com/frappe/$app" "$commit"
	git -C ~/approved/"$app" checkout --quiet -B "$branch" FETCH_HEAD
	check_commit ~/approved/"$app" "$commit"
}

check_commit() {
	local head
	head=$(git -C "$1" rev-parse HEAD)
	echo "$1 is at $head"
	if [ "$head" != "$2" ]; then
		echo "The approved commit is $2"
		exit 1
	fi
}

cd ~ || exit

sudo apt update
sudo apt remove -y mysql-server mysql-client || true
sudo apt install -y libcups2-dev redis-server mariadb-client libmariadb-dev

pip install frappe-bench

approved_copy frappe "$FRAPPE_COMMIT" "$FRAPPE_BRANCH"
approved_copy erpnext "$ERPNEXT_COMMIT" "$ERPNEXT_BRANCH"
approved_copy hrms "$HRMS_COMMIT" "$HRMS_BRANCH"

bench init --skip-assets --python "$(which python)" --frappe-path ~/approved/frappe --frappe-branch "$FRAPPE_BRANCH" ~/frappe-bench

mkdir -p ~/frappe-bench/sites/test_site
cp -r "${GITHUB_WORKSPACE}/.github/helper/site_config.json" ~/frappe-bench/sites/test_site/

mariadb --host 127.0.0.1 --port 3306 -u root -proot -e "SET GLOBAL character_set_server = 'utf8mb4'"
mariadb --host 127.0.0.1 --port 3306 -u root -proot -e "SET GLOBAL collation_server = 'utf8mb4_unicode_ci'"
mariadb --host 127.0.0.1 --port 3306 -u root -proot -e "CREATE USER IF NOT EXISTS 'test_frappe'@'localhost' IDENTIFIED BY 'test_frappe'"
mariadb --host 127.0.0.1 --port 3306 -u root -proot -e "CREATE DATABASE IF NOT EXISTS test_frappe"
mariadb --host 127.0.0.1 --port 3306 -u root -proot -e "GRANT ALL PRIVILEGES ON \`test_frappe\`.* TO 'test_frappe'@'localhost'"
mariadb --host 127.0.0.1 --port 3306 -u root -proot -e "FLUSH PRIVILEGES"

cd ~/frappe-bench || exit

sed -i 's/watch:/# watch:/g' Procfile
sed -i 's/schedule:/# schedule:/g' Procfile

bench get-app ~/approved/erpnext --branch "$ERPNEXT_BRANCH"
bench get-app ~/approved/hrms --branch "$HRMS_BRANCH"
bench get-app --overwrite za_local "${GITHUB_WORKSPACE}"
bench setup requirements --dev

check_commit apps/frappe "$FRAPPE_COMMIT"
check_commit apps/erpnext "$ERPNEXT_COMMIT"
check_commit apps/hrms "$HRMS_COMMIT"

CI=Yes bench build --apps frappe,erpnext,hrms,za_local
start_redis_port 11000
start_redis_port 13000
bench --site test_site reinstall --yes
bench --site test_site install-app erpnext
bench --site test_site install-app hrms
bench --site test_site install-app za_local
