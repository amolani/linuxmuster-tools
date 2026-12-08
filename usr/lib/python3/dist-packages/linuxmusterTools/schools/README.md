# schools

Create a new school of a [linuxmuster.net](https://www.linuxmuster.net) server.

---

## Requirements

- Run as root on the linuxmuster.net server
- `net` (samba-common-bin), `sophomorix-postinst`, `sophomorix-school`

---

## Usage

```python
from linuxmusterTools.schools import create_school

# share on this server, in /srv/samba/schools/agy
create_school('agy')

# share on a fileserver: the server only keeps a DFS link to //file01.example.lan/agy
create_school('agy', fileserver='file01.example.lan')

# continue a creation that failed
create_school('agy', exist_ok=True)
```

`create_school()` runs these steps and returns their log:

1. Share of the school. A local share is set up like `linuxmuster-setup` sets up the share of `default-school`. With a fileserver, the share is a DFS link (`msdfs root`, `msdfs proxy`). The share must already exist on the fileserver, with quotas and the same administrator password, because sophomorix writes to it.
2. `sophomorix-postinst <school>` writes `<school>/<school>.school.conf` and the netlogon scripts.
3. The school is added to `SCHOOLS=` in the `[global]` section of `/etc/linuxmuster/sophomorix/sophomorix.conf`. The rest of the file stays as it is (comments, CRLF line endings, mode and owner).
4. `sophomorix-school --create --school <school>` creates the OU, the groups and the directories.

Share and school.conf come before `SCHOOLS=`, because every sophomorix command stops while a school of `sophomorix.conf` has no share or no school.conf.

An existing school is refused with `SchoolExistsError`. After a failure, run it again with `exist_ok=True`: share and `SCHOOLS=` are only completed (a share left half done too), the two sophomorix commands run again. They keep what exists; `sophomorix-postinst` rewrites the `lmn` netlogon scripts of the school, the `custom` ones stay. One creation runs at a time. A share with the same name and other settings is refused. The local share gets `valid users` like the share of `default-school` (`administrator` and `@SCHOOLS`), the directory ACLs set by sophomorix separate the schools.

School names have 2 to 10 characters: lower case letters and digits, starting with a letter. The name prefixes the groups and the devices of the school (`agy-teachers`, `agy-pc01`), and a computer account has at most 15 characters.

Errors: `ValueError` for an invalid name or fileserver, `SchoolExistsError` for an existing school, `SchoolCreateError` if a step fails (its `log` has the log up to the error).
